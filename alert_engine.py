"""
实时相似度监控引擎 — 后台线程定期将「已保存走势片段」与全市场做相似扫描，
发现高相似度新标的时生成提醒并持久化到 JSON。

存储文件:
  data/monitors.json  — 监控项配置
  data/alerts.json    — 提醒历史（最多保留 500 条）
  data/alert_engine_state.json — 引擎状态（当日日线数据是否已更新）
"""
import json
import threading
import time
import traceback
import uuid
from datetime import datetime
from pathlib import Path

import numpy as np
import pandas as pd

DATA_DIR = Path(__file__).parent / "data"
MONITORS_FILE = DATA_DIR / "monitors.json"
ALERTS_FILE = DATA_DIR / "alerts.json"
STATE_FILE = DATA_DIR / "alert_engine_state.json"

INTRADAY_PERIODS = ("1min", "5min", "30min", "60min")
SUPPORTED_PERIODS = INTRADAY_PERIODS + ("daily",)

COOLDOWN_HOURS = 4          # 同一监控+同一标的的提醒冷却时间
SCORE_RISE_REALERT = 3.0    # 冷却期后分数上升多少可再次提醒
ALERTS_MAX = 500            # 提醒历史上限
DAILY_RUN_HOUR = 15         # 日线监控运行时间: 15:30 之后
DAILY_RUN_MINUTE = 30
LOOP_INTERVAL = 10          # 引擎主循环间隔（秒）

_lock = threading.Lock()
_stop = threading.Event()
_thread = None


# ============================================================
#  JSON 持久化（写操作全部走锁 + 原子替换）
# ============================================================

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


# ============================================================
#  监控项 CRUD
# ============================================================

def load_monitors() -> list[dict]:
    return _load_json(MONITORS_FILE, [])


def save_monitors(monitors: list[dict]):
    with _lock:
        _save_json(MONITORS_FILE, monitors)


def add_monitor(cfg: dict) -> dict:
    period = cfg.get("period", "daily")
    if period not in SUPPORTED_PERIODS:
        raise ValueError(f"暂不支持 {period} 周期的监控（支持分钟级和日线）")

    monitor = {
        "id": str(uuid.uuid4())[:8],
        "code": cfg["code"],
        "name": cfg.get("name", cfg["code"]),
        "start": cfg["start"],
        "end": cfg["end"],
        "period": period,
        "note": cfg.get("note", ""),
        "market": cfg.get("market", "all"),
        "mode": cfg.get("mode", "price"),
        "threshold": float(cfg.get("threshold", 70)),
        "freq_minutes": int(cfg.get("freq_minutes", 5)) if period in INTRADAY_PERIODS else None,
        "enabled": True,
        "created_at": datetime.now().strftime("%Y-%m-%d %H:%M"),
        # 运行状态
        "last_run_at": None,
        "last_data_ts": None,
        "last_codes": [],
        "last_scores": {},
        "alerted": {},
    }
    monitors = load_monitors()
    monitors.append(monitor)
    save_monitors(monitors)
    return monitor


def update_monitor(monitor_id: str, **fields) -> dict | None:
    monitors = load_monitors()
    for m in monitors:
        if m["id"] == monitor_id:
            m.update(fields)
            save_monitors(monitors)
            return m
    return None


def delete_monitor(monitor_id: str) -> bool:
    monitors = load_monitors()
    new = [m for m in monitors if m["id"] != monitor_id]
    if len(new) == len(monitors):
        return False
    save_monitors(new)
    return True


# ============================================================
#  提醒
# ============================================================

def load_alerts() -> list[dict]:
    return _load_json(ALERTS_FILE, [])


def append_alerts(new_alerts: list[dict]):
    with _lock:
        alerts = _load_json(ALERTS_FILE, [])
        alerts.extend(new_alerts)
        if len(alerts) > ALERTS_MAX:
            alerts = alerts[-ALERTS_MAX:]
        _save_json(ALERTS_FILE, alerts)


def mark_alert_read(alert_id: str) -> bool:
    with _lock:
        alerts = _load_json(ALERTS_FILE, [])
        found = False
        for a in alerts:
            if a["id"] == alert_id:
                a["read"] = True
                found = True
        if found:
            _save_json(ALERTS_FILE, alerts)
    return found


def mark_all_read():
    with _lock:
        alerts = _load_json(ALERTS_FILE, [])
        for a in alerts:
            a["read"] = True
        _save_json(ALERTS_FILE, alerts)


def unread_count() -> int:
    return sum(1 for a in load_alerts() if not a.get("read"))


# ============================================================
#  日线数据自动更新（每日首次日线监控前执行一次）
# ============================================================

def _daily_refresh_done_today() -> bool:
    state = _load_json(STATE_FILE, {})
    return state.get("last_daily_refresh") == datetime.now().strftime("%Y-%m-%d")


def refresh_daily_data():
    """增量更新候选池日线 CSV 并重建 npz 缓存（每天最多一次，后台执行）"""
    if _daily_refresh_done_today():
        return
    from concurrent.futures import ThreadPoolExecutor
    import data_cache
    from search_engine import init_candidate_pool
    from data_fetcher import fetch_stock_kline, fetch_future_kline

    candidates = init_candidate_pool()
    print(f"[监控] 开始更新 {len(candidates)} 只标的的日线数据（每日一次）...")
    t0 = time.time()

    def _upd(c):
        try:
            if c["type"] == "future":
                fetch_future_kline(c["code"], start_date="20150101")
            else:
                fetch_stock_kline(c["code"], start_date="20150101")
        except Exception:
            pass

    with ThreadPoolExecutor(max_workers=4) as ex:
        list(ex.map(_upd, candidates))

    print(f"[监控] 日线 CSV 更新完成 ({time.time()-t0:.0f}s)，重建 npz 缓存...")
    data_cache.build_cache()
    data_cache._cache = None  # 使 load_cache 下次重新加载新缓存

    _save_json(STATE_FILE, {"last_daily_refresh": datetime.now().strftime("%Y-%m-%d")})
    print("[监控] npz 缓存重建完成")


# ============================================================
#  扫描逻辑
# ============================================================

_is_future_cache: dict = {}

def _is_future(code: str) -> bool:
    if code in _is_future_cache:
        return _is_future_cache[code]
    result = False
    fl = DATA_DIR / "future_list.csv"
    if fl.exists():
        try:
            df = pd.read_csv(fl, dtype={"code": str})
            result = code in set(df["code"])
        except Exception:
            pass
    _is_future_cache[code] = result
    return result


def _fetch_query_df(code: str, period: str, force: bool) -> pd.DataFrame:
    from data_fetcher import fetch_stock_kline, fetch_future_kline
    if _is_future(code):
        return fetch_future_kline(code, start_date="20150101",
                                  period=period, force_refresh=force)
    return fetch_stock_kline(code, start_date="20150101", period=period)


def _extract_segment(df: pd.DataFrame, start, end, is_intraday: bool) -> pd.DataFrame:
    """与 server.api_search 一致的段截取逻辑：分钟级支持 Unix 时间戳"""
    if is_intraday:
        try:
            s_ts, e_ts = int(start), int(end)
        except (ValueError, TypeError):
            s_dt, e_dt = pd.to_datetime(start), pd.to_datetime(end)
            return df[(df["date"] >= s_dt) & (df["date"] <= e_dt)]
        ts = df["date"].astype("int64") // 1_000_000_000
        return df[(ts >= s_ts) & (ts <= e_ts)]
    s_dt, e_dt = pd.to_datetime(start), pd.to_datetime(end)
    return df[(df["date"] >= s_dt) & (df["date"] <= e_dt)]


def _run_monitor(m: dict):
    """对单个监控项执行一次全市场扫描，生成新提醒"""
    import search_engine as se

    period = m.get("period", "daily")
    is_intraday = period in INTRADAY_PERIODS

    df = _fetch_query_df(m["code"], period, force=is_intraday)
    if df is None or df.empty:
        print(f"[监控] {m['id']} 查询标的 {m['code']} 数据为空，跳过")
        return

    # 数据新鲜度：最新 K 线时间没变（非交易时段等）就不重复扫描
    last_ts = str(df["date"].iloc[-1])
    if m.get("last_data_ts") == last_ts:
        return

    seg = _extract_segment(df, m["start"], m["end"], is_intraday)
    min_bars = 20 if is_intraday else 10
    if len(seg) < min_bars:
        print(f"[监控] {m['id']} 查询段K线不足 ({len(seg)}<{min_bars})，跳过")
        return

    mode = m.get("mode", "price")
    market = m.get("market", "all")
    print(f"[监控] 扫描 {m['id']} ({m['code']} {m.get('name','')}, {period}, "
          f"{mode}, 阈值{m.get('threshold', 80)}%)...")

    if mode == "macd":
        results = se.search_macd(seg, top_n=30, market=market,
                                 query_code=m["code"], period=period, verbose=False)
    elif is_intraday:
        results = se.search_intraday(seg, top_n=30, period=period, market=market,
                                     query_code=m["code"], verbose=False)
    else:
        results = se.search_current(seg, top_n=30, market=market, verbose=False)

    threshold = float(m.get("threshold", 70))
    hits = [r for r in results if r["score"] >= threshold]

    now = datetime.now()
    alerted = dict(m.get("alerted", {}))
    last_scores = dict(m.get("last_scores", {}))
    prev_codes = set(m.get("last_codes", []))

    seg_label = m.get("note") or f"{m['code']} {m.get('name', '')}"
    new_alerts = []
    for r in hits:
        code = r["code"]
        is_new = code not in prev_codes

        cooled = True
        last_alert = alerted.get(code)
        if last_alert:
            try:
                cooled = (now - datetime.fromisoformat(last_alert)).total_seconds() \
                         > COOLDOWN_HOURS * 3600
            except Exception:
                cooled = True

        score_up = r["score"] >= last_scores.get(code, 0) + SCORE_RISE_REALERT

        if is_new or (cooled and score_up):
            new_alerts.append({
                "id": str(uuid.uuid4())[:8],
                "monitor_id": m["id"],
                "seg_label": seg_label,
                "code": code,
                "name": r.get("name", code),
                "type": r.get("type", "stock"),
                "score": r["score"],
                "dtw_dist": r.get("dtw_dist"),
                "pearson_corr": r.get("pearson_corr"),
                "match_start": r.get("match_start", ""),
                "match_end": r.get("match_end", ""),
                "period": period,
                "triggered_at": now.strftime("%Y-%m-%d %H:%M:%S"),
                "read": False,
            })
            alerted[code] = now.isoformat()

    # 清理 7 天前的冷却记录，避免字典无限增长
    cutoff = now.timestamp() - 7 * 86400
    alerted = {c: t for c, t in alerted.items()
               if _iso_ts(t) > cutoff}

    update_monitor(
        m["id"],
        last_run_at=now.isoformat(),
        last_data_ts=last_ts,
        last_codes=[r["code"] for r in results],
        last_scores={r["code"]: r["score"] for r in results},
        alerted=alerted,
    )

    if new_alerts:
        append_alerts(new_alerts)
        print(f"[监控] {m['id']} 产生 {len(new_alerts)} 条新提醒: "
              + ", ".join(f"{a['code']}({a['score']}%)" for a in new_alerts))
    else:
        print(f"[监控] {m['id']} 扫描完成，无新提醒 (命中 {len(hits)} 只)")


def _iso_ts(s: str) -> float:
    try:
        return datetime.fromisoformat(s).timestamp()
    except Exception:
        return 0.0


# ============================================================
#  引擎主循环
# ============================================================

def _is_due(m: dict, now: datetime) -> bool:
    if not m.get("enabled", True):
        return False
    last = m.get("last_run_at")
    last_dt = None
    if last:
        try:
            last_dt = datetime.fromisoformat(last)
        except Exception:
            last_dt = None

    if m.get("period", "daily") in INTRADAY_PERIODS:
        freq = int(m.get("freq_minutes") or 5)
        return last_dt is None or (now - last_dt).total_seconds() >= freq * 60

    # 日线：每天收盘后跑一次
    if (now.hour, now.minute) < (DAILY_RUN_HOUR, DAILY_RUN_MINUTE):
        return False
    return last_dt is None or last_dt.date() < now.date()


def _loop():
    while not _stop.is_set():
        try:
            monitors = load_monitors()
            now = datetime.now()
            due = [m for m in monitors if _is_due(m, now)]

            # 有日线监控要跑时，先确保今日日线数据已更新
            if any(m.get("period", "daily") not in INTRADAY_PERIODS for m in due):
                try:
                    refresh_daily_data()
                except Exception:
                    print(f"[监控] 日线数据更新失败:\n{traceback.format_exc()}")

            for m in due:
                try:
                    _run_monitor(m)
                except Exception:
                    print(f"[监控] 监控 {m.get('id')} 扫描异常:\n{traceback.format_exc()}")
                    # 标记已运行，避免异常监控每 10 秒重试打爆数据接口
                    update_monitor(m["id"], last_run_at=datetime.now().isoformat())
        except Exception:
            print(f"[监控] 引擎循环异常:\n{traceback.format_exc()}")
        _stop.wait(LOOP_INTERVAL)


def start_alert_engine():
    """启动后台监控线程（幂等）"""
    global _thread
    if _thread and _thread.is_alive():
        return
    _stop.clear()
    _thread = threading.Thread(target=_loop, daemon=True, name="alert-engine")
    _thread.start()
    print("[监控] 实时相似度提醒引擎已启动")


def stop_alert_engine():
    _stop.set()
