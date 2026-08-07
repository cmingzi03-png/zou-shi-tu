"""
Render 部署专用：构建期货精简缓存（~80个品种，约30秒）。

只拉取日线数据存为 NPZ 快照，供 search_engine 使用。
"""
import sys
import time
from pathlib import Path

import numpy as np
import pandas as pd

from data_fetcher import fetch_future_kline, FUTURE_DIR, DATA_DIR

STOCK_LIST = DATA_DIR / "stock_list.csv"
FUTURE_LIST = DATA_DIR / "future_list.csv"
CACHE_PATH = DATA_DIR / "price_cache.npz"
META_PATH = DATA_DIR / "price_cache_meta.csv"

MAX_DAYS = 2000  # 最多拉取的天数


def build():
    print("🔨 构建期货精简缓存...")

    all_prices = []
    all_volumes = []
    all_dates = None
    meta_rows = []
    col_idx = 0

    # 期货
    fl = pd.read_csv(FUTURE_LIST, dtype={"code": str})
    codes = fl["code"].tolist()
    total = len(codes)
    print(f"  期货品种: {total}")

    for i, code in enumerate(codes):
        try:
            df = fetch_future_kline(code, start_date="20150101", period="daily")
            if df is None or df.empty or len(df) < 50:
                continue

            closes = df.set_index("date")["close"].astype(float)
            volumes = df.set_index("date")["volume"].astype(float)

            if all_dates is None:
                all_dates = closes.index
            else:
                all_dates = all_dates.union(closes.index)

            all_prices.append(closes)
            all_volumes.append(volumes)
            meta_rows.append({
                "code": code,
                "col_idx": col_idx,
                "market": "future",
            })
            col_idx += 1
        except Exception as e:
            print(f"    {code} 跳过: {e}")

        if (i + 1) % 10 == 0:
            print(f"    {i+1}/{total}...")

    # 对齐到统一日期索引
    if not all_prices:
        print("❌ 无有效数据")
        sys.exit(1)

    from pandas import DateOffset
    aligned_dates = all_dates.sort_values()
    n_dates = len(aligned_dates)

    price_mat = np.full((n_dates, col_idx), np.nan, dtype=np.float32)
    vol_mat = np.zeros((n_dates, col_idx), dtype=np.float32)

    for i, (s_close, s_vol) in enumerate(zip(all_prices, all_volumes)):
        aligned_close = s_close.reindex(aligned_dates).values.astype(np.float32)
        aligned_vol = s_vol.reindex(aligned_dates).fillna(0).values.astype(np.float32)
        price_mat[:, i] = aligned_close
        vol_mat[:, i] = aligned_vol

    # 保存
    np.savez_compressed(CACHE_PATH, dates=aligned_dates.values, prices=price_mat, volumes=vol_mat)
    pd.DataFrame(meta_rows).to_csv(META_PATH, index=False)

    print(f"✅ 缓存构建完成: {col_idx} 个品种, {n_dates} 个交易日")
    print(f"   文件: {CACHE_PATH} ({CACHE_PATH.stat().st_size // 1024}KB)")
    print(f"   索引: {META_PATH}")


if __name__ == "__main__":
    build()
