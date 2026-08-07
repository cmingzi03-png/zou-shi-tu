"""
数据拉取模块 - 基于 AKShare 获取 A 股和期货日 K 线数据
数据缓存到本地 CSV，避免重复请求
"""
import os
import time
from pathlib import Path
from datetime import datetime, timedelta

import akshare as ak
import pandas as pd

# 数据缓存目录
DATA_DIR = Path(__file__).parent / "data"
STOCK_DIR = DATA_DIR / "stocks"
FUTURE_DIR = DATA_DIR / "futures"


def ensure_dirs():
    """确保缓存目录存在"""
    STOCK_DIR.mkdir(parents=True, exist_ok=True)
    FUTURE_DIR.mkdir(parents=True, exist_ok=True)


def get_stock_list() -> pd.DataFrame:
    """
    获取 A 股股票列表（仅沪深两市）
    返回: DataFrame，包含 code, name 列
    """
    cache_path = DATA_DIR / "stock_list.csv"
    if cache_path.exists():
        return pd.read_csv(cache_path, dtype={"code": str})

    print("正在获取 A 股股票列表...")
    try:
        # 获取沪深 A 股列表
        df_sh = ak.stock_info_a_code_name()
        df = df_sh[df_sh["code"].str.match(r"^(60[0-4]|688|00[0-3]|30[0-2])\d{3}$")]
        df = df.rename(columns={"code": "code", "name": "name"})
        df = df[["code", "name"]].drop_duplicates()
        df.to_csv(cache_path, index=False)
        print(f"  获取到 {len(df)} 只 A 股")
        return df
    except Exception as e:
        print(f"  获取股票列表失败: {e}")
        # 尝试备用接口
        try:
            df = ak.stock_zh_a_spot_em()
            df = df[["代码", "名称"]].rename(columns={"代码": "code", "名称": "name"})
            df.to_csv(cache_path, index=False)
            print(f"  获取到 {len(df)} 只 A 股（备用接口）")
            return df
        except Exception as e2:
            print(f"  备用接口也失败: {e2}")
            raise


def get_future_list() -> pd.DataFrame:
    """
    获取国内期货主力合约列表
    返回: DataFrame，包含 code, name 列
    """
    cache_path = DATA_DIR / "future_list.csv"
    if cache_path.exists():
        return pd.read_csv(cache_path, dtype={"code": str})

    print("正在获取期货合约列表...")
    try:
        df = ak.futures_main_sina()
        df = df[["symbol", "name"]].rename(columns={"symbol": "code", "name": "name"})
        df.to_csv(cache_path, index=False)
        print(f"  获取到 {len(df)} 个期货品种")
        return df
    except Exception as e:
        print(f"  获取期货列表失败: {e}")
        # 手动指定常见期货品种
        common_futures = [
            ("RB0", "螺纹钢"), ("CU0", "沪铜"), ("AU0", "沪金"),
            ("AG0", "沪银"), ("M0", "豆粕"), ("Y0", "豆油"),
            ("P0", "棕榈油"), ("TA0", "PTA"), ("MA0", "甲醇"),
            ("RU0", "橡胶"), ("I0", "铁矿石"), ("J0", "焦炭"),
            ("JM0", "焦煤"), ("ZC0", "动力煤"), ("FG0", "玻璃"),
            ("CF0", "棉花"), ("SR0", "白糖"), ("C0", "玉米"),
            ("CS0", "淀粉"), ("JD0", "鸡蛋"), ("L0", "塑料"),
            ("PP0", "聚丙烯"), ("V0", "PVC"), ("BU0", "沥青"),
            ("FU0", "燃油"), ("SP0", "纸浆"), ("EG0", "乙二醇"),
            ("EB0", "苯乙烯"), ("SA0", "纯碱"), ("PF0", "短纤"),
            ("SN0", "沪锡"), ("NI0", "沪镍"), ("ZN0", "沪锌"),
            ("PB0", "沪铅"), ("AL0", "沪铝"),
        ]
        df = pd.DataFrame(common_futures, columns=["code", "name"])
        df.to_csv(cache_path, index=False)
        print(f"  使用预设列表 {len(df)} 个期货品种")
        return df


def _stock_symbol_prefix(code: str) -> str:
    """获取新浪接口的代码前缀"""
    if code.startswith(("6", "9")):
        return f"sh{code}"
    elif code.startswith(("0", "3", "2")):
        return f"sz{code}"
    return code


def _normalize_kline_df(df: pd.DataFrame, keep_cols: list[str] = None) -> pd.DataFrame:
    """标准化 K 线 DataFrame 列名"""
    if keep_cols is None:
        keep_cols = ["date", "open", "high", "low", "close", "volume", "amount"]
    # 中文列名 → 英文列名
    rename_map = {
        "日期": "date", "开盘": "open", "最高": "high",
        "最低": "low", "收盘": "close", "成交量": "volume",
        "成交额": "amount",
        "开盘价": "open", "最高价": "high", "最低价": "low",
        "收盘价": "close",
        "时间": "date", "day": "date",
    }
    for cn, en in rename_map.items():
        if cn in df.columns and en not in df.columns:
            df = df.rename(columns={cn: en})
    cols = [c for c in keep_cols if c in df.columns]
    df = df[cols].copy()
    df["date"] = pd.to_datetime(df["date"])
    return df


def fetch_stock_kline(code: str, start_date: str = "20200101",
                      end_date: str = None, period: str = "daily",
                      force_refresh: bool = False) -> pd.DataFrame:
    """
    拉取单只股票 K 线数据（支持多周期）

    参数:
        code: 股票代码，如 '600519'
        start_date: 起始日期 '20200101'
        end_date: 结束日期，默认今天
        period: 1min | 5min | 30min | 60min | daily | weekly | monthly
        force_refresh: 是否强制重新拉取

    返回: DataFrame，包含 date, open, high, low, close, volume, amount
    """
    if end_date is None:
        end_date = datetime.now().strftime("%Y%m%d")

    cache_path = STOCK_DIR / f"{code}_{period}.csv"

    # ---- 分钟级别 ----
    if period in ("1min", "5min", "30min", "60min"):
        return _fetch_stock_minute(code, period, force_refresh, cache_path)

    # ---- 日/周/月线 ----
    periods_map = {"daily": "daily", "weekly": "weekly", "monthly": "monthly"}
    ak_period = periods_map.get(period, "daily")

    return _fetch_stock_period(code, start_date, end_date, ak_period,
                                force_refresh, cache_path)


def _fetch_stock_minute(code: str, period: str, force_refresh: bool,
                         cache_path: Path) -> pd.DataFrame:
    """拉取分钟级 K 线（仅近期数据，不缓存长期）"""
    period_map = {"1min": "1", "5min": "5", "30min": "30", "60min": "60"}
    ak_period = period_map.get(period, "5")

    symbol = _stock_symbol_prefix(code)

    # 分钟数据时效性很强，缓存5分钟内有效
    if not force_refresh and cache_path.exists():
        mtime = os.path.getmtime(cache_path)
        if time.time() - mtime < 300:  # 5分钟缓存
            df = pd.read_csv(cache_path)
            df["date"] = pd.to_datetime(df["date"])
            return df

    try:
        df = ak.stock_zh_a_minute(symbol=symbol, period=ak_period)
        if df is None or df.empty:
            return pd.DataFrame()
        df = _normalize_kline_df(df)
        df.to_csv(cache_path, index=False)
        return df
    except Exception as e:
        print(f"  拉取分钟数据 {code} {period} 失败: {e}")
        if cache_path.exists():
            df = pd.read_csv(cache_path)
            df["date"] = pd.to_datetime(df["date"])
            return df
        return pd.DataFrame()


def _is_cache_fresh(cache_max_date: pd.Timestamp, end_date: str) -> bool:
    """判断缓存是否仍然新鲜（考虑非交易日）。"""
    end_dt = pd.to_datetime(end_date)
    if cache_max_date >= end_dt:
        return True
    # 非交易日兜底：今天可能是周末/节假日，缓存最新日期在 4 天内视为新鲜
    gap_days = (end_dt - cache_max_date).days
    if gap_days <= 4:
        today = datetime.now()
        # 周末 or 周一（覆盖周五收盘后到周一开盘前的窗口）
        if today.weekday() in (5, 6, 0):
            return True
    return False


def _fetch_stock_period(code: str, start_date: str, end_date: str,
                         period: str, force_refresh: bool,
                         cache_path: Path) -> pd.DataFrame:
    """拉取日/周/月线 K 线数据"""
    # 检查缓存
    if not force_refresh and cache_path.exists():
        df = pd.read_csv(cache_path)
        df["date"] = pd.to_datetime(df["date"])
        if _is_cache_fresh(df["date"].max(), end_date):
            start = pd.to_datetime(start_date)
            return df[(df["date"] >= start) & (df["date"] <= pd.to_datetime(end_date))]

    symbol = _stock_symbol_prefix(code)

    # 多接口尝试
    max_retries = 3
    for attempt in range(max_retries):
        try:
            # 新浪接口（日线最稳定）
            if period == "daily":
                df = ak.stock_zh_a_daily(
                    symbol=symbol,
                    start_date=start_date, end_date=end_date,
                    adjust="qfq"
                )
            else:
                # 周线/月线用 eastmoney 接口
                df = ak.stock_zh_a_hist(
                    symbol=code, period=period,
                    start_date=start_date, end_date=end_date,
                    adjust="qfq"
                )
            df = _normalize_kline_df(df)

            # 合并缓存
            if cache_path.exists():
                old = pd.read_csv(cache_path)
                old["date"] = pd.to_datetime(old["date"])
                df = pd.concat([old, df]).drop_duplicates("date").sort_values("date")

            df.to_csv(cache_path, index=False)
            if attempt > 0:
                print(f"    重试成功")
            return df

        except Exception as e:
            if attempt < max_retries - 1:
                wait = (attempt + 1) * 3
                print(f"    尝试 {attempt+1}/{max_retries} 失败，{wait}秒后重试...")
                time.sleep(wait)
            else:
                # fallback: 都用 eastmoney
                try:
                    df = ak.stock_zh_a_hist(
                        symbol=code, period=period,
                        start_date=start_date, end_date=end_date,
                        adjust="qfq"
                    )
                    df = _normalize_kline_df(df)
                    df.to_csv(cache_path, index=False)
                    return df
                except Exception:
                    pass

                print(f"  拉取 {code} 失败（{max_retries}次重试后）: {e}")
                if cache_path.exists():
                    df = pd.read_csv(cache_path)
                    df["date"] = pd.to_datetime(df["date"])
                    return df
                return pd.DataFrame()


def fetch_future_kline(code: str, start_date: str = "20200101",
                       end_date: str = None, period: str = "daily",
                       force_refresh: bool = False) -> pd.DataFrame:
    """
    拉取单只期货 K 线数据（支持日线和分钟线）

    参数:
        code: 期货代码，如 'RB0'（螺纹钢主力连续）
        start_date: 起始日期
        end_date: 结束日期
        period: daily | 1min | 5min | 30min | 60min
        force_refresh: 强制刷新

    返回: DataFrame，包含 date, open, high, low, close, volume, amount
    """
    if end_date is None:
        end_date = datetime.now().strftime("%Y%m%d")

    # 分钟级别单独处理
    if period in ("1min", "5min", "30min", "60min"):
        return _fetch_future_minute(code, period, force_refresh)

    cache_path = FUTURE_DIR / f"{code}_daily.csv"

    if not force_refresh and cache_path.exists():
        df = pd.read_csv(cache_path)
        df["date"] = pd.to_datetime(df["date"])
        if _is_cache_fresh(df["date"].max(), end_date):
            start = pd.to_datetime(start_date)
            return df[(df["date"] >= start) & (df["date"] <= pd.to_datetime(end_date))]

    print(f"  拉取期货 {code} K线数据...")
    try:
        df = ak.futures_zh_daily_sina(symbol=code)
        df = df.rename(columns={
            "日期": "date", "开盘价": "open", "最高价": "high",
            "最低价": "low", "收盘价": "close", "成交量": "volume",
            "成交额": "amount"
        })
        keep_cols = ["date", "open", "high", "low", "close", "volume", "amount"]
        df = df[[c for c in keep_cols if c in df.columns]]
        df["date"] = pd.to_datetime(df["date"])

        if cache_path.exists():
            old = pd.read_csv(cache_path)
            old["date"] = pd.to_datetime(old["date"])
            df = pd.concat([old, df]).drop_duplicates("date").sort_values("date")

        df.to_csv(cache_path, index=False)
        return df

    except Exception as e:
        print(f"  拉取期货 {code} 失败: {e}")
        if cache_path.exists():
            df = pd.read_csv(cache_path)
            df["date"] = pd.to_datetime(df["date"])
            return df
        return pd.DataFrame()


def _fetch_future_1min(code: str, force_refresh: bool) -> pd.DataFrame:
    """
    拉取新浪期货 1 分钟 K 线，累积式缓存。
    每次拉取最新的 ~1023 根，与本地历史合并去重，数据随时间持续增长。
    """
    cache_path = FUTURE_DIR / f"{code}_1min.csv"

    # 缓存 60 秒内直接返回（不强刷时），确保分钟数据足够新鲜
    if not force_refresh and cache_path.exists():
        mtime = os.path.getmtime(cache_path)
        if time.time() - mtime < 60:
            df = pd.read_csv(cache_path)
            df["date"] = pd.to_datetime(df["date"])
            return df

    try:
        df = ak.futures_zh_minute_sina(symbol=code)
        if df is None or df.empty:
            raise ValueError("empty")
        # 列名: datetime, open, high, low, close, volume, hold
        df = df.rename(columns={"datetime": "date", "hold": "amount"})
        if "amount" not in df.columns:
            df["amount"] = 0
        keep_cols = ["date", "open", "high", "low", "close", "volume", "amount"]
        df = df[[c for c in keep_cols if c in df.columns]]
        df["date"] = pd.to_datetime(df["date"])

        # ★ 累积式合并：新数据与旧缓存按日期去重
        if cache_path.exists():
            old = pd.read_csv(cache_path)
            old["date"] = pd.to_datetime(old["date"])
            df = (pd.concat([old, df])
                    .drop_duplicates("date", keep="last")
                    .sort_values("date"))

        df.to_csv(cache_path, index=False)
        return df
    except Exception as e:
        print(f"  拉取期货分钟数据 {code} 失败: {e}")
        if cache_path.exists():
            df = pd.read_csv(cache_path)
            df["date"] = pd.to_datetime(df["date"])
            return df
        return pd.DataFrame()


def _fetch_future_minute(code: str, period: str, force_refresh: bool) -> pd.DataFrame:
    """
    期货分钟级 K 线——1min 累积缓存 + 按需实时重采样到目标周期。
    仅支持: 1min | 5min | 30min | 60min
    """
    # 先获取/更新 1 分钟原始数据
    df1 = _fetch_future_1min(code, force_refresh)
    if df1.empty or period == "1min":
        return df1

    # 重采样到目标周期
    rule = {"5min": "5min", "30min": "30min", "60min": "60min"}[period]
    out = (df1.set_index("date")
               .resample(rule)
               .agg({"open": "first", "high": "max", "low": "min",
                     "close": "last", "volume": "sum", "amount": "sum"})
               .dropna(subset=["close"])
               .reset_index())
    return out


def batch_fetch_stocks(codes: list[str],
                       start_date: str = "20200101",
                       end_date: str = None,
                       sleep_interval: float = 0.3) -> dict:
    """
    批量拉取股票数据

    参数:
        codes: 股票代码列表
        start_date / end_date: 日期范围
        sleep_interval: 每次请求间隔（秒），避免被封

    返回: {code: DataFrame}
    """
    ensure_dirs()
    results = {}
    for i, code in enumerate(codes):
        df = fetch_stock_kline(code, start_date, end_date)
        if not df.empty:
            results[code] = df
        if i % 10 == 9:
            print(f"  进度: {i+1}/{len(codes)}")
        time.sleep(sleep_interval)
    return results


def batch_fetch_futures(codes: list[str],
                        start_date: str = "20200101",
                        end_date: str = None,
                        sleep_interval: float = 0.5) -> dict:
    """批量拉取期货数据"""
    ensure_dirs()
    results = {}
    for i, code in enumerate(codes):
        df = fetch_future_kline(code, start_date, end_date)
        if not df.empty:
            results[code] = df
        if i % 10 == 9:
            print(f"  进度: {i+1}/{len(codes)}")
        time.sleep(sleep_interval)
    return results


# ---- 初始化 ----
ensure_dirs()
