"""
统一数据管线 — 提供单一入口获取指定合约 + 周期的 K 线数据。
自动选择数据源: CTP 实时数据优先，降级到 AKShare CSV 缓存。
"""
import pandas as pd
from data_fetcher import fetch_future_kline


def get_kline(code: str, period: str = "1min",
              prefer_live: bool = True) -> pd.DataFrame:
    """
    获取合约 K 线数据。

    prefer_live=True:
      - 分钟级: 优先从 CTP TickStore 取实时 bar
      - 降级: AKShare CSV 缓存
    prefer_live=False:
      - 直接走 AKShare 历史数据
    """
    if prefer_live and period in ("1min", "5min", "30min", "60min"):
        try:
            from ctp_adapter.data_bridge import get_live_kline
            live = get_live_kline(code, period)
            if not live.empty:
                # 与历史 CSV 合并，填充 CTP 连接前的时段
                hist = fetch_future_kline(code, period=period, force_refresh=False)
                if not hist.empty:
                    combined = pd.concat([hist, live]).drop_duplicates(
                        "date", keep="last"
                    ).sort_values("date")
                    return combined
                return live
        except Exception:
            pass
    return fetch_future_kline(code, period=period,
                              force_refresh=(period != "daily"))
