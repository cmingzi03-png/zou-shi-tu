"""
内存数据缓存 — 将所有股票数据预加载为 numpy 数组，搜索时直接读取

3400+ rows × 7 columns × 499 stocks × 8 bytes ≈ 95 MB，完全可放入内存
"""
import sys
import time
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).parent))
from data_fetcher import STOCK_DIR, DATA_DIR

CACHE_PATH = DATA_DIR / "price_cache.npz"
META_PATH = DATA_DIR / "price_cache_meta.csv"


def build_cache():
    """
    将所有 CSV（A股 + 期货）中的 close 价格数据打包成一个 .npz 文件
    + 元信息 CSV (市场类型, code->column 映射)

    .npz 格式:
      - dates: (N,) 所有日期（联合索引）
      - prices: (N, M) float32
      - volumes: (N, M) float32
    meta CSV:
      - code, col_idx, market
    """
    from data_fetcher import FUTURE_DIR

    csv_files = sorted(STOCK_DIR.glob("*_daily.csv")) + sorted(FUTURE_DIR.glob("*_daily.csv"))
    if not csv_files:
        print("没有找到 CSV 文件，请先运行 build_index.py")
        return

    print(f"构建缓存: {len(csv_files)} 个 CSV 文件 (A股+期货)")

    # 第一遍：收集所有日期
    all_dates = set()
    for f in csv_files:
        try:
            df = pd.read_csv(f, usecols=["date"])
            all_dates.update(df["date"].tolist())
        except Exception:
            continue

    dates = sorted(all_dates)
    n_dates = len(dates)
    print(f"  日期范围: {dates[0]} ~ {dates[-1]}, 共 {n_dates} 天")

    # 第二遍：构建数组
    n_stocks = len(csv_files)
    price_matrix = np.full((n_dates, n_stocks), np.nan, dtype=np.float32)
    volume_matrix = np.full((n_dates, n_stocks), np.nan, dtype=np.float32)
    meta = []

    for col_idx, f in enumerate(csv_files):
        code = f.stem.replace("_daily", "")
        # 判断市场类型
        market = "future" if str(f.parent).endswith("futures") else "stock"

        try:
            df = pd.read_csv(f)
            df["date"] = df["date"].astype(str)
            # 向量化: 按日期对齐到联合日期索引，缺失日为 NaN
            df = df.drop_duplicates("date").set_index("date").reindex(dates)
            price_matrix[:, col_idx] = pd.to_numeric(
                df["close"], errors="coerce").values
            if "volume" in df.columns:
                volume_matrix[:, col_idx] = pd.to_numeric(
                    df["volume"], errors="coerce").values
        except Exception as e:
            print(f"  读取 {code} 失败: {e}")
            continue

        meta.append({"code": code, "col_idx": col_idx, "market": market})

        if (col_idx + 1) % 100 == 0:
            print(f"  处理: {col_idx+1}/{n_stocks}")

    # 保存
    np.savez_compressed(
        CACHE_PATH,
        dates=np.array(dates, dtype=str),
        prices=price_matrix,
        volumes=volume_matrix,
    )
    pd.DataFrame(meta).to_csv(META_PATH, index=False)

    size_mb = CACHE_PATH.stat().st_size / 1024 / 1024
    print(f"\n缓存构建完成:")
    print(f"  股票数: {n_stocks}")
    print(f"  日期数: {n_dates}")
    print(f"  价格矩阵: {price_matrix.shape} ({price_matrix.nbytes/1024/1024:.1f} MB)")
    print(f"  文件大小: {size_mb:.1f} MB")
    print(f"  保存到: {CACHE_PATH}")


# ---- 全局缓存（搜索时使用） ----

_cache: dict = None


def load_cache() -> dict:
    """
    加载缓存到内存
    返回: {
        'dates': ndarray (N,) str,
        'prices': ndarray (N, M) float32,
        'volumes': ndarray (N, M) float32,
        'code_to_col': {code: col_idx},
        'col_to_code': {col_idx: code},
    }
    """
    global _cache
    if _cache is not None:
        return _cache

    if not CACHE_PATH.exists():
        print(f"[data_cache] 缓存文件不存在，返回空缓存（将使用 CSV 文件逐个查询，速度较慢）")
        _cache = {
            "dates": np.array([], dtype=str),
            "prices": np.array([[]], dtype=np.float32),
            "volumes": np.array([[]], dtype=np.float32),
            "code_to_col": {},
            "col_to_code": {},
        }
        return _cache

    t0 = time.time()
    data = np.load(CACHE_PATH, allow_pickle=True)
    meta = pd.read_csv(META_PATH, dtype={"code": str, "market": str})

    _cache = {
        "dates": data["dates"],
        "prices": data["prices"],
        "volumes": data["volumes"],
        "code_to_col": dict(zip(meta["code"], meta["col_idx"])),
        "col_to_code": {i: c for c, i in zip(meta["code"], meta["col_idx"])},
        "code_to_market": dict(zip(meta["code"], meta.get("market", ["stock"] * len(meta)))),
    }
    print(f"缓存加载: {(time.time()-t0)*1000:.0f}ms, "
          f"{len(_cache['code_to_col'])} 只股票")
    return _cache


def get_price_series(code: str, cache: dict = None) -> np.ndarray | None:
    """
    获取一只股票的收盘价序列（去掉 NaN）
    """
    if cache is None:
        cache = load_cache()

    if code not in cache["code_to_col"]:
        return None

    col = cache["code_to_col"][code]
    prices = cache["prices"][:, col]
    # 去掉 NaN
    valid = ~np.isnan(prices)
    return prices[valid].astype(np.float64)


def get_stock_dataframe(code: str, cache: dict = None) -> pd.DataFrame | None:
    """
    获取一只股票的完整 DataFrame（兼容现有接口）
    """
    if cache is None:
        cache = load_cache()

    if code not in cache["code_to_col"]:
        return None

    col = cache["code_to_col"][code]
    prices = cache["prices"][:, col]
    volumes = cache["volumes"][:, col]
    dates = cache["dates"]

    # 去掉 NaN
    valid = ~np.isnan(prices)
    df = pd.DataFrame({
        "date": pd.to_datetime(dates[valid]),
        "close": prices[valid].astype(np.float64),
        "volume": volumes[valid].astype(np.float64),
        # 对于形态匹配，open/high/low 不是必需的
        "open": prices[valid].astype(np.float64),
        "high": prices[valid].astype(np.float64),
        "low": prices[valid].astype(np.float64),
    })
    return df


if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="cmd")

    sub.add_parser("build", help="构建缓存")

    p_test = sub.add_parser("test", help="测试缓存加载速度")
    p_test.add_argument("--code", default="600519")

    args = parser.parse_args()

    if args.cmd == "build":
        build_cache()
    elif args.cmd == "test":
        cache = load_cache()
        print(f"股票数量: {len(cache['code_to_col'])}")
        prices = get_price_series(args.code, cache)
        if prices is not None:
            print(f"{args.code}: {len(prices)} 个价格, "
                  f"范围 [{prices[0]:.2f}, {prices[-1]:.2f}]")
        else:
            print(f"{args.code}: 不在缓存中")
    else:
        parser.print_help()
