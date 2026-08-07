"""
CTP 数据 → 内部 DataFrame 格式的桥接层。

职责:
- 将 CTP raw tick dict → 标准化字段
- 将 TickStore 累积的 bar → 与 data_fetcher 兼容的 DataFrame 格式
"""
import pandas as pd

from .tick_store import get_tick_store


def tick_to_dict(raw_tick: dict) -> dict:
    """标准 tick dict 字段提取"""
    return {
        "InstrumentID": str(raw_tick.get("InstrumentID", "")),
        "LastPrice": float(raw_tick.get("LastPrice", 0) or 0),
        "Volume": float(raw_tick.get("Volume", 0) or 0),
        "OpenPrice": float(raw_tick.get("OpenPrice", 0) or 0),
        "HighestPrice": float(raw_tick.get("HighestPrice", 0) or 0),
        "LowestPrice": float(raw_tick.get("LowestPrice", 0) or 0),
        "PreClosePrice": float(raw_tick.get("PreClosePrice", 0) or 0),
        "UpdateTime": str(raw_tick.get("UpdateTime", "")),
        "UpdateMillisec": int(raw_tick.get("UpdateMillisec", 0) or 0),
    }


def get_live_kline(code: str, period: str = "1min") -> pd.DataFrame:
    """
    获取某合约的实时 K 线数据。
    返回格式与 data_fetcher.fetch_future_kline() 兼容。
    """
    store = get_tick_store()
    return store.get_resampled(code, period)
