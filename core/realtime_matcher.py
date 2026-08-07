"""
事件驱动实时形态匹配引擎 — 替代 alert_engine 的轮询模式。

与 alert_engine.py 的关键区别:
- alert_engine: 定时轮询 (10s) → 拉取全量数据 → 全市场扫描
- realtime_matcher: 订阅 bar.complete 事件 → 仅对完成 bar 的合约做增量匹配

架构:
  1. 启动时加载 monitors.json (复用 alert_engine 的监控配置格式)
  2. 订阅 event_bus 的 "bar.complete" 事件
  3. 当某合约新 bar 完成时:
     a. 检查该合约是否在任意 monitor 的候选池中
     b. 取该合约最近 N 根 bar 与 monitor 的查询段做三步形态评分
     c. 若分数 > threshold，发 "match.high_score" 事件
"""
import json
import uuid
from datetime import datetime
from pathlib import Path

import numpy as np
import pandas as pd

from core.event_bus import subscribe, emit
from core.pipeline import get_kline
from shape_matcher import compute_shape_score, precompute_query
from search_engine import init_candidate_pool

DATA_DIR = Path(__file__).parent.parent / "data"
MONITORS_FILE = DATA_DIR / "monitors.json"
ALERTS_FILE = DATA_DIR / "alerts.json"

COOLDOWN_MINUTES = 60  # 同一 monitor + code 的冷却时间（分钟）
MAX_ALERTS = 500       # 提醒历史上限


def _load_json(path: Path, default):
    try:
        if path.exists():
            with open(path) as f:
                return json.load(f)
    except Exception:
        pass
    return default


def _save_json(path: Path, obj):
    path.parent.mkdir(exist_ok=True)
    tmp = path.with_suffix(".tmp")
    with open(tmp, "w") as f:
        json.dump(obj, f, ensure_ascii=False, indent=2)
    tmp.replace(path)


class RealtimeMatcher:
    """事件驱动实时形态匹配引擎"""

    def __init__(self):
        self._monitors: list[dict] = []
        self._query_cache: dict[str, dict] = {}   # monitor_id → precomputed query
        self._alerted: dict[str, dict] = {}        # monitor_id → {code: last_alert_ts}

    def start(self):
        """启动引擎: 加载监控项 + 订阅 bar 完成事件"""
        self._load_monitors()
        subscribe("bar.complete", self._on_bar_complete)
        print(f"[RealtimeMatcher] 已启动，监控 {len(self._monitors)} 个形态")

    def stop(self):
        """停止引擎"""
        from core.event_bus import unsubscribe
        unsubscribe("bar.complete", self._on_bar_complete)

    def reload(self):
        """重新加载监控配置"""
        self.stop()
        self._query_cache.clear()
        self.start()

    def _load_monitors(self):
        monitors = _load_json(MONITORS_FILE, [])
        self._monitors = [m for m in monitors if m.get("enabled", True)]
        # 预计算所有查询段
        for m in self._monitors:
            q = self._precompute_query(m)
            if q is not None:
                self._query_cache[m["id"]] = q

    def _precompute_query(self, monitor: dict) -> dict | None:
        """预计算 monitor 的查询段特征"""
        code = monitor["code"]
        period = monitor.get("period", "daily")
        df = get_kline(code, period=period, prefer_live=False)
        if df.empty:
            return None

        # 截取查询段
        start = monitor["start"]
        end = monitor["end"]
        if period in ("1min", "5min", "30min", "60min"):
            try:
                s = pd.to_datetime(int(start), unit="s")
                e = pd.to_datetime(int(end), unit="s")
            except (ValueError, TypeError):
                s = pd.to_datetime(start)
                e = pd.to_datetime(end)
        else:
            s = pd.to_datetime(start)
            e = pd.to_datetime(end)

        seg = df[(df["date"] >= s) & (df["date"] <= e)]
        if len(seg) < 10:
            return None

        prices = seg["close"].values.astype(float)
        return precompute_query(prices)

    def _on_bar_complete(self, contract_id: str, bar: dict):
        """当一个 1min bar 完成时被调用"""
        for m in self._monitors:
            if not m.get("enabled", True):
                continue
            period = m.get("period", "daily")
            if period not in ("1min", "5min", "30min", "60min"):
                continue  # 日线 monitor 不走实时

            market = m.get("market", "all")
            if market == "stock":
                continue  # 期货引擎不处理股票

            self._check_match(m, contract_id)

    def _check_match(self, monitor: dict, code: str):
        """对指定合约执行形态匹配"""
        query_pre = self._query_cache.get(monitor["id"])
        if query_pre is None:
            return

        period = monitor.get("period", "1min")
        df = get_kline(code, period=period)
        if df.empty or len(df) < 20:
            return

        # 取最近 N 根 bar (与查询段等长)
        q_len = len(query_pre["prices"])
        recent = df["close"].values[-q_len:].astype(float)
        if len(recent) < 10:
            return

        result = compute_shape_score(query_pre["prices"], recent, _query_pre=query_pre)
        threshold = float(monitor.get("threshold", 70)) / 100.0

        if result["score"] >= threshold:
            self._maybe_alert(monitor, code, result)

    def _maybe_alert(self, monitor: dict, code: str, result: dict):
        """检查冷却期，决定是否发出提醒"""
        mid = monitor["id"]
        now_ts = datetime.now().timestamp()

        if mid not in self._alerted:
            self._alerted[mid] = {}

        last_ts = self._alerted[mid].get(code, 0)
        if (now_ts - last_ts) < COOLDOWN_MINUTES * 60:
            return  # 冷却期内

        self._alerted[mid][code] = now_ts
        alert = self._create_alert(monitor, code, result)
        self._save_alert(alert)
        emit("match.high_score", alert)

    def _create_alert(self, monitor: dict, code: str, result: dict) -> dict:
        """创建提醒记录"""
        now = datetime.now()
        return {
            "id": str(uuid.uuid4())[:8],
            "monitor_id": monitor["id"],
            "seg_label": monitor.get("note", monitor["code"]),
            "code": code,
            "name": code,
            "type": "future",
            "score": round(result["score"] * 100, 1),
            "contour_score": round(result["contour_score"] * 100, 1),
            "skeleton_score": round(result["skeleton_score"] * 100, 1),
            "dtw_score": round(result["dtw_score"] * 100, 1),
            "period": monitor.get("period", "daily"),
            "triggered_at": now.strftime("%Y-%m-%d %H:%M:%S"),
            "read": False,
        }

    def _save_alert(self, alert: dict):
        """持久化提醒到 alerts.json"""
        alerts = _load_json(ALERTS_FILE, [])
        alerts.insert(0, alert)
        if len(alerts) > MAX_ALERTS:
            alerts = alerts[:MAX_ALERTS]
        _save_json(ALERTS_FILE, alerts)
