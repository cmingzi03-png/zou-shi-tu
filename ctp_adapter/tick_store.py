"""
Tick 存储 + 多周期 OHLC bar 合成。

设计:
- 每接收一个 tick，更新对应合约的"进行中 bar"
- bar 完成时（新的一分钟开始），发出 bar_complete 事件
- 支持从 1min 实时重采样到 5min/30min/60min
"""
import threading
from collections import defaultdict
from datetime import datetime

import pandas as pd


class TickStore:
    """维护每个合约的 tick 缓存和实时 K 线"""

    def __init__(self, max_bars: int = 1440):
        self._lock = threading.Lock()
        self._max_bars = max_bars

        # contract_id → accumulated 1min bars DataFrame
        self._bars: dict[str, pd.DataFrame] = {}
        # contract_id → current (in-progress) bar
        self._current_bar: dict[str, dict] = {}
        # contract_id → bar 起始时间 (用于判断新 bar)
        self._bar_start: dict[str, datetime] = {}

        # 事件钩子
        self.on_bar_complete = None  # callable(contract_id, bar_dict)

    def on_tick(self, contract_id: str, tick: dict):
        """处理一个 tick: 更新进行中 bar，必要时完成旧 bar"""
        contract_id = contract_id.lower()
        last_price = float(tick.get("LastPrice", 0) or 0)
        volume = float(tick.get("Volume", 0) or 0)
        if last_price <= 0:
            return

        update_time = tick.get("UpdateTime", "")
        now = datetime.now()
        if update_time:
            try:
                h, m, s = update_time.split(":")
                now = now.replace(hour=int(h), minute=int(m), second=int(s) % 60)
            except Exception:
                pass

        bar_minute = now.replace(second=0, microsecond=0)

        with self._lock:
            cb = self._current_bar.get(contract_id)
            last_start = self._bar_start.get(contract_id)

            if cb is None or (last_start and bar_minute > last_start):
                # ★ 新 bar 开始: 先完成旧 bar
                if cb is not None:
                    self._complete_bar(contract_id, cb)

                # 初始化新 bar
                self._current_bar[contract_id] = {
                    "date": bar_minute,
                    "open": last_price,
                    "high": last_price,
                    "low": last_price,
                    "close": last_price,
                    "volume": 0,
                }
                self._bar_start[contract_id] = bar_minute

            # 更新进行中 bar
            bar = self._current_bar[contract_id]
            bar["high"] = max(bar["high"], last_price)
            bar["low"] = min(bar["low"], last_price)
            bar["close"] = last_price
            bar["volume"] += volume

    def _complete_bar(self, contract_id: str, bar: dict):
        """持久化一个完成的 1min bar 并发出事件"""
        new_row = pd.DataFrame([bar])
        if contract_id in self._bars:
            self._bars[contract_id] = pd.concat(
                [self._bars[contract_id], new_row], ignore_index=True
            ).tail(self._max_bars)
        else:
            self._bars[contract_id] = new_row

        if self.on_bar_complete:
            self.on_bar_complete(contract_id, bar)

    def get_bars(self, contract_id: str) -> pd.DataFrame:
        """返回某合约的累积 1min bar（含进行中 bar）"""
        with self._lock:
            df = self._bars.get(contract_id, pd.DataFrame()).copy()
            if contract_id in self._current_bar:
                current = pd.DataFrame([self._current_bar[contract_id]])
                df = pd.concat([df, current], ignore_index=True)
        return df

    def get_resampled(self, contract_id: str, period: str) -> pd.DataFrame:
        """从 1min bar 重采样到目标周期"""
        df = self._bars.get(contract_id, pd.DataFrame()).copy()
        if df.empty or period == "1min":
            return self.get_bars(contract_id)

        rule = {"5min": "5min", "30min": "30min", "60min": "60min"}[period]
        df = df.set_index("date")
        resampled = (
            df.resample(rule)
            .agg({
                "open": "first", "high": "max", "low": "min",
                "close": "last", "volume": "sum",
            })
            .dropna(subset=["close"])
            .reset_index()
        )
        # 附加进行中 bar
        if contract_id in self._current_bar:
            cb = self._current_bar[contract_id]
            cb_df = pd.DataFrame([cb])
            resampled = pd.concat([resampled, cb_df], ignore_index=True)
        return resampled


# 全局单例
_store: TickStore | None = None


def get_tick_store() -> TickStore:
    """获取全局 TickStore 单例"""
    global _store
    if _store is None:
        _store = TickStore()
    return _store
