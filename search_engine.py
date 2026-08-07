"""
当前走势匹配引擎 — 只匹配每只股票最新 N 天 vs 查询段

模型: 查询段 ≈ 候选股最新 N 天走势 → 相似度排名
用途: 发现「当前正在走出类似形态」的标的
"""
import time
import sys
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor, as_completed

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).parent))
from data_cache import load_cache, get_price_series
from matcher import (
    segment_features, zscore_normalize,
    compute_dtw_distance, compute_pearson_correlation,
    compute_similarity_score,
)
from shape_matcher import compute_shape_score, precompute_query

# 所有候选标的的元信息
_candidate_meta: list[dict] = []


def init_candidate_pool():
    """加载候选池（A股+期货）的代码和名称。只包含 npz 缓存中实际有数据的标的。"""
    global _candidate_meta
    if _candidate_meta:
        return _candidate_meta

    DATA_DIR = Path(__file__).parent / "data"

    # 先加载 npz 缓存中的代码集合（实际可搜索的标的）
    try:
        cache = load_cache()
        cached_codes = set(cache["code_to_col"].keys())
    except Exception:
        cached_codes = None  # npz 不可用时回退全量列表

    # A股
    sl_path = DATA_DIR / "stock_list.csv"
    if sl_path.exists():
        stocks = pd.read_csv(sl_path, dtype={"code": str})
        for _, r in stocks.iterrows():
            code = str(r["code"])
            if cached_codes is None or code in cached_codes:
                _candidate_meta.append({
                    "code": code,
                    "name": str(r["name"]),
                    "type": "stock",
                })

    # 期货
    fl_path = DATA_DIR / "future_list.csv"
    if fl_path.exists():
        futures = pd.read_csv(fl_path, dtype={"code": str})
        for _, r in futures.iterrows():
            code = str(r["code"])
            if cached_codes is None or code in cached_codes:
                _candidate_meta.append({
                    "code": code,
                    "name": str(r["name"]),
                    "type": "future",
                })

    return _candidate_meta


def search_current(query_df: pd.DataFrame,
                   top_n: int = 20,
                   market: str = "all",
                   verbose: bool = True) -> list[dict]:
    """
    搜索当前走势与查询段最相似的标的

    对于每只候选标的，取「最近 len(query_df) 个交易日」的收盘价，
    与查询段做 DTW + 皮尔逊相关 + 特征评分。

    参数:
        query_df: 查询段数据 (含 close 列)
        top_n: 返回前 N
        market: "stock" | "future" | "all"
        verbose: 打印进度

    返回: [{code, name, type, score, dtw_dist, pearson_corr, match_days}, ...]
    """
    start_time = time.time()
    query_len = len(query_df)
    query_close = zscore_normalize(query_df["close"].values.astype(float))
    query_features = segment_features(query_df)

    # 加载缓存
    cache = load_cache()
    candidates = init_candidate_pool()

    # 过滤类型
    if market == "stock":
        candidates = [c for c in candidates if c["type"] == "stock"]
    elif market == "future":
        candidates = [c for c in candidates if c["type"] == "future"]

    if verbose:
        dmap = {1: "上涨📈", -1: "下跌📉", 0: "震荡↔️"}
        print(f"\n查询段: {query_len}天 "
              f"趋势:{dmap.get(query_features['direction'], '?')} "
              f"收益率:{query_features['total_return']:.2%} "
              f"波动率:{query_features['daily_vol']:.4f}")
        print(f"候选池: {len(candidates)} 个标的 (A股+期货)")
        print(f"匹配模式: 最新 {query_len} 天走势")

    # 获取查询段代码（跳过自身）
    # query_df 没有 code 信息，但我们通过价格匹配来跳过自身

    # 并行匹配
    results = []
    workers = min(8, max(2, __import__('multiprocessing').cpu_count()))

    # 构建任务
    tasks = []
    for c in candidates:
        prices = get_price_series(c["code"], cache)
        if prices is not None and len(prices) >= query_len:
            # 取最新的 query_len 天
            recent = prices[-query_len:]
            tasks.append((c, recent))

    if verbose:
        print(f"有效候选: {len(tasks)} (数据不足的被跳过)")

    def match_one(args):
        c, recent = args
        try:
            # 跳过自身：如果价格序列完全一致
            if np.array_equal(recent, query_df["close"].values.astype(float)[-len(recent):]):
                return None

            seg_norm = zscore_normalize(recent)
            dtw_dist = compute_dtw_distance(query_close, seg_norm)
            pearson_corr = compute_pearson_correlation(query_close, seg_norm)

            # 构建简易 DataFrame 用于特征提取
            seg_df = pd.DataFrame({
                "open": recent,
                "high": recent,
                "low": recent,
                "close": recent,
                "volume": np.zeros(len(recent)),
            })
            seg_feats = segment_features(seg_df)
            score = compute_similarity_score(dtw_dist, pearson_corr, query_features, seg_feats)

            if score > 0.3:
                return {
                    "code": c["code"],
                    "name": c["name"],
                    "type": c["type"],
                    "score": round(score * 100, 1),
                    "dtw_dist": round(dtw_dist, 4),
                    "pearson_corr": round(pearson_corr, 3),
                    "match_days": len(recent),
                    "match_start": "最近",
                    "match_end": f"{len(recent)}天",
                }
        except Exception:
            pass
        return None

    with ThreadPoolExecutor(max_workers=workers) as executor:
        futures = {executor.submit(match_one, t): t for t in tasks}
        for future in as_completed(futures):
            r = future.result()
            if r is not None:
                results.append(r)

    # 排序
    results.sort(key=lambda x: x["score"], reverse=True)

    # 去重 + Top N
    seen = set()
    final = []
    for r in results:
        if r["code"] not in seen:
            seen.add(r["code"])
            final.append(r)
        if len(final) >= top_n:
            break

    elapsed = time.time() - start_time
    if verbose:
        print(f"匹配完成: {len(final)} 结果, 耗时 {elapsed:.1f}s")

    # 缓存最后耗时
    globals()['_last_elapsed'] = elapsed

    return final


_last_elapsed = 0.0


# ============================================================
#  基于 SQLite 预计算索引的快速搜索（cli.py search-fast / stats 使用）
# ============================================================

INDEX_DB_PATH = Path(__file__).parent / "data" / "market_index.db"


def index_stats() -> dict:
    """返回预计算特征索引的统计信息"""
    import sqlite3

    if not INDEX_DB_PATH.exists():
        return {"status": "not_ready"}

    conn = sqlite3.connect(str(INDEX_DB_PATH))
    cur = conn.cursor()
    cur.execute("SELECT COUNT(*) FROM stocks")
    stock_count = cur.fetchone()[0]
    cur.execute("SELECT COUNT(*) FROM segments")
    segment_count = cur.fetchone()[0]
    cur.execute("""
        SELECT window_size, COUNT(*), AVG(daily_vol), AVG(turning_points)
        FROM segments GROUP BY window_size ORDER BY window_size
    """)
    window_stats = cur.fetchall()
    cur.execute("SELECT direction, COUNT(*) FROM segments GROUP BY direction")
    direction_stats = cur.fetchall()
    conn.close()

    return {
        "status": "ready",
        "stock_count": stock_count,
        "segment_count": segment_count,
        "db_size_mb": INDEX_DB_PATH.stat().st_size / 1024 / 1024,
        "window_stats": window_stats,
        "direction_stats": direction_stats,
    }


def search(query_df: pd.DataFrame,
           top_n: int = 20,
           max_coarse: int = 300,
           verbose: bool = True) -> list[dict]:
    """
    基于预计算索引的两阶段快速搜索

    阶段1 (粗筛): SQLite 按「窗口大小 + 趋势方向 + 波动率接近」
                 从数十万预计算片段中取出 max_coarse 个候选
    阶段2 (精排): 对候选片段做 DTW + 皮尔逊 + 特征综合评分

    返回: [{code, score, dtw_dist, pearson_corr, start_date, end_date}, ...]
          score 为 0~1 小数
    """
    import sqlite3

    if not INDEX_DB_PATH.exists():
        raise FileNotFoundError(
            f"索引不存在: {INDEX_DB_PATH}\n"
            f"请先运行: python cli.py build-index"
        )

    start_time = time.time()
    query_len = len(query_df)
    query_close = zscore_normalize(query_df["close"].values.astype(float))
    query_features = segment_features(query_df)

    conn = sqlite3.connect(str(INDEX_DB_PATH))
    cur = conn.cursor()

    # 选与查询段长度最接近的预计算窗口
    cur.execute("SELECT DISTINCT window_size FROM segments ORDER BY window_size")
    window_sizes = [r[0] for r in cur.fetchall()]
    if not window_sizes:
        conn.close()
        return []
    ws = min(window_sizes, key=lambda w: abs(w - query_len))

    # 粗筛: 方向一致，按波动率接近程度排序
    cur.execute("""
        SELECT code, start_idx, end_idx, start_date, end_date
        FROM segments
        WHERE window_size = ? AND direction = ?
        ORDER BY ABS(daily_vol - ?)
        LIMIT ?
    """, (ws, query_features["direction"],
          query_features["daily_vol"], max_coarse))
    coarse = cur.fetchall()
    conn.close()

    if verbose:
        print(f"粗筛: 窗口={ws}天 方向={query_features['direction']} "
              f"候选={len(coarse)} (耗时 {time.time()-start_time:.1f}s)")

    # 精排
    cache = load_cache()
    results = []
    for code, start_idx, end_idx, start_date, end_date in coarse:
        prices = get_price_series(code, cache)
        if prices is None or end_idx >= len(prices):
            continue
        seg_close = prices[start_idx:end_idx + 1]
        if len(seg_close) < ws or np.std(seg_close) < 1e-8:
            continue

        seg_norm = zscore_normalize(seg_close)
        dtw_dist = compute_dtw_distance(query_close, seg_norm)
        pearson_corr = compute_pearson_correlation(query_close, seg_norm)

        seg_df = pd.DataFrame({
            "open": seg_close, "high": seg_close,
            "low": seg_close, "close": seg_close,
            "volume": np.zeros(len(seg_close)),
        })
        seg_feats = segment_features(seg_df)
        score = compute_similarity_score(
            dtw_dist, pearson_corr, query_features, seg_feats
        )
        if score > 0.3:
            results.append({
                "code": code,
                "score": score,
                "dtw_dist": dtw_dist,
                "pearson_corr": pearson_corr,
                "start_date": start_date,
                "end_date": end_date,
            })

    # 同一标的只保留得分最高的片段
    results.sort(key=lambda x: x["score"], reverse=True)
    seen = set()
    final = []
    for r in results:
        if r["code"] not in seen:
            seen.add(r["code"])
            final.append(r)
        if len(final) >= top_n:
            break

    globals()['_last_elapsed'] = time.time() - start_time
    if verbose:
        print(f"精排完成: {len(final)} 结果, 总耗时 {_last_elapsed:.1f}s")
    return final


def _daily_prefilter(query_code: str, query_len: int,
                     candidates: list[dict], top_k: int = 200) -> list[dict]:
    """
    用日线数据快速筛选候选池。
    取查询股最近 N 天日线走势，与候选股日线做皮尔逊相关，取 top_k。
    大幅减少需要拉取分钟数据的标的数，同时保证候选质量。
    """
    cache = load_cache()
    query_prices = get_price_series(query_code, cache)
    if query_prices is None or len(query_prices) < query_len:
        # 无法获取查询股日线，直接返回前 top_k 只候选
        return candidates[:top_k]

    query_daily = zscore_normalize(query_prices[-query_len:])
    scored = []
    for c in candidates:
        prices = get_price_series(c["code"], cache)
        if prices is None or len(prices) < query_len:
            continue
        recent = prices[-query_len:]
        if np.std(recent) < 1e-8:
            continue
        try:
            r = np.corrcoef(query_daily, zscore_normalize(recent))[0, 1]
            if not np.isnan(r):
                # 只保留正相关（走势同向），负相关的最终评分会被方向一致性过滤掉
                scored.append((c, r))
        except Exception:
            continue

    scored.sort(key=lambda x: x[1], reverse=True)
    if not scored:
        return candidates[:top_k]
    return [c for c, _ in scored[:top_k]]


def search_intraday(query_df: pd.DataFrame,
                    top_n: int = 20,
                    period: str = "5min",
                    market: str = "all",
                    max_candidates: int = 200,
                    query_code: str = None,
                    verbose: bool = True) -> list[dict]:
    """
    分钟级相似走势搜索 — 两阶段：日线预筛选 + 分钟 DTW 精排

    参数:
        query_df: 查询段数据 (含 close 列)
        top_n: 返回前 N
        period: 1min | 5min | 30min | 60min
        market: stock | future | all
        max_candidates: 分钟级最多拉取数量（控制耗时）
        query_code: 查询标自身的代码，用于排除
        verbose: 打印进度

    返回: [{code, name, type, score, dtw_dist, pearson_corr, match_days}, ...]
    """
    from data_fetcher import fetch_stock_kline, fetch_future_kline

    start_time = time.time()
    query_len = len(query_df)
    query_close = zscore_normalize(query_df["close"].values.astype(float))
    query_features = segment_features(query_df)

    candidates = init_candidate_pool()
    if market == "stock":
        candidates = [c for c in candidates if c["type"] == "stock"]
    elif market == "future":
        candidates = [c for c in candidates if c["type"] == "future"]

    # 排除查询标的自身
    if query_code:
        candidates = [c for c in candidates if c["code"] != query_code]

    total = len(candidates)

    # ---- 阶段1: 日线预筛选（期货全量跳过） ----
    if market == "future":
        # 期货只有 83 只，全量扫描更快
        if verbose:
            print(f"\n📊 期货全量扫描: {len(candidates)} 只，跳过预筛选")
    else:
        if verbose:
            print(f"\n📊 阶段1: 日线预筛选 {total} 只标的 (目标: Top {max_candidates})")
        t1 = time.time()
        prefilter_days = min(query_len, 30)
        if query_code:
            candidates = _daily_prefilter(query_code, prefilter_days, candidates, max_candidates)
        else:
            # 无查询代码时随机抽样，避免永远只扫列表前 N 只
            import random
            candidates = random.sample(candidates,
                                       min(max_candidates, len(candidates)))
        if verbose:
            print(f"  预筛选耗时: {time.time()-t1:.1f}s, 候选池: {len(candidates)} 只")

    # ---- 阶段2: 分钟数据 DTW 精排 ----
    if verbose:
        print(f"📊 阶段2: 拉取 {period} 数据并 DTW 匹配 ({len(candidates)} 只)")

    results = []
    workers = min(8, max(3, __import__('multiprocessing').cpu_count()))
    fetch_count = 0
    fail_count = 0

    def match_one(c):
        nonlocal fetch_count, fail_count
        try:
            if c["type"] == "future":
                df = fetch_future_kline(c["code"], period=period)
            else:
                df = fetch_stock_kline(c["code"], period=period)
            fetch_count += 1
            if df is None or len(df) < query_len:
                return None

            # 取候选标的最新 query_len 根 K 线——当前走势匹配
            recent = df["close"].values[-query_len:].astype(float)
            recent_dates = df["date"].values[-query_len:]
            ts_start = recent_dates[0]
            ts_end = recent_dates[-1]

            # 统一格式化为 "YYYY-MM-DD HH:MM"（消除纳秒和 T 符号）
            def _fmt(ts):
                try:
                    return pd.Timestamp(ts).strftime('%Y-%m-%d %H:%M')
                except Exception:
                    return str(ts)[:19]

            if np.std(recent) < 1e-8:
                return None

            seg_norm = zscore_normalize(recent)
            dtw_dist = compute_dtw_distance(query_close, seg_norm)
            pearson_corr = compute_pearson_correlation(query_close, seg_norm)

            seg_df = pd.DataFrame({
                "open": df["open"].values[-query_len:].astype(float),
                "high": df["high"].values[-query_len:].astype(float),
                "low": df["low"].values[-query_len:].astype(float),
                "close": recent,
                "volume": df["volume"].values[-query_len:].astype(float) if "volume" in df.columns else np.zeros(query_len),
            })
            seg_feats = segment_features(seg_df)
            score = compute_similarity_score(dtw_dist, pearson_corr, query_features, seg_feats)

            if score > 0.2:  # 分钟级降低阈值
                return {
                    "code": c["code"],
                    "name": c["name"],
                    "type": c["type"],
                    "score": round(score * 100, 1),
                    "dtw_dist": round(dtw_dist, 4),
                    "pearson_corr": round(pearson_corr, 3),
                    "match_days": query_len,
                    "match_start": _fmt(ts_start),
                    "match_end": _fmt(ts_end),
                }
        except Exception:
            fail_count += 1
        return None

    with ThreadPoolExecutor(max_workers=workers) as executor:
        futures = {executor.submit(match_one, c): c for c in candidates}
        for future in as_completed(futures):
            r = future.result()
            if r is not None:
                results.append(r)

    results.sort(key=lambda x: x["score"], reverse=True)
    seen = set()
    final = []
    for r in results:
        if r["code"] not in seen:
            seen.add(r["code"])
            final.append(r)
        if len(final) >= top_n:
            break

    elapsed = time.time() - start_time
    globals()['_last_elapsed'] = elapsed
    if verbose:
        skip_info = f", 失败 {fail_count}" if fail_count > 0 else ""
        print(f"✅ 匹配完成: 拉取 {fetch_count} 只, 结果 {len(final)}, 总耗时 {elapsed:.1f}s{skip_info}")

    return final


# ============================================================
#  纯形态匹配 — 不受K线根数限制
# ============================================================

# 多窗口大小，用于「当前形态选股」模式取候选标的最新数据
_SHAPE_WINDOWS = [20, 30, 45, 60, 90]
# 当前选股模式：候选标最新数据的最大回看K线数
_MAX_LOOKBACK = 120


def _shape_prefilter(query_prices: np.ndarray, candidates: list[dict],
                    cache: dict, top_k: int = 300) -> list[dict]:
    """
    快速预筛选：对候选取最近 N 天日线，去趋势后做皮尔逊相关，用 |r| 排序。
    去趋势消除基线漂移对相关性的影响，用绝对值保留反向但形态相似的候选。
    """
    from scipy.signal import detrend as _sp_detrend

    q_len = len(query_prices)
    # 去趋势 + zscore 后再做相关，形态相似的信号无论方向如何都保留
    query_dt = zscore_normalize(_sp_detrend(query_prices))
    scored = []
    for c in candidates:
        prices = get_price_series(c["code"], cache)
        if prices is None or len(prices) < max(q_len, 10):
            continue
        recent = prices[-q_len:]
        if np.std(recent) < 1e-8:
            continue
        try:
            cand_dt = zscore_normalize(_sp_detrend(recent))
            r = np.corrcoef(query_dt, cand_dt)[0, 1]
            if not np.isnan(r):
                # 用 |r| 排序，反向形态也保留
                scored.append((c, abs(r)))
        except Exception:
            continue
    scored.sort(key=lambda x: x[1], reverse=True)
    return [c for c, _ in scored[:top_k]] if scored else candidates[:top_k]


def search_shape_current(query_df: pd.DataFrame,
                         top_n: int = 30,
                         market: str = "all",
                         batch_size: int = 100,
                         verbose: bool = True):
    """
    纯形态匹配 — 当前走势模式（生成器，逐批 yield）。

    对每只候选标的取最新一段数据（多窗口: 20/30/45/60/90根），
    分别与查询段做三步形态评分，取最高分。每完成 batch_size 个候选即 yield 一批。

    Yields: [{code, name, type, score, contour_score, skeleton_score,
              dtw_score, match_days, match_start, match_end}, ...]
    """
    import time as _time
    start_time = _time.time()
    query_close = query_df["close"].values.astype(float)
    q_len = len(query_close)

    cache = load_cache()
    candidates = init_candidate_pool()

    if market == "stock":
        candidates = [c for c in candidates if c["type"] == "stock"]
    elif market == "future":
        candidates = [c for c in candidates if c["type"] == "future"]

    if verbose:
        print(f"\n🧬 纯形态-当前选股: 查询段 {q_len}根K线, "
              f"候选池 {len(candidates)} 标的")

    # 有效候选
    valid_candidates = []
    for c in candidates:
        prices = get_price_series(c["code"], cache)
        if prices is not None and len(prices) >= 10:
            valid_candidates.append(c)

    if verbose:
        print(f"  有效候选: {len(valid_candidates)} (数据不足的被跳过)")

    # ★ 预筛选：候选太多时先用去趋势 Pearson 粗筛，再精算三步评分
    if len(valid_candidates) > 200:
        t0 = _time.time() if verbose else 0
        valid_candidates = _shape_prefilter(query_close, valid_candidates, cache, top_k=300)
        if verbose:
            print(f"  预筛选: {len(valid_candidates)} 候选 ({(_time.time()-t0)*1000:.0f}ms)")

    # 确定要试的窗口大小：基于查询段长度按比例扩展，覆盖不同时间尺度的形态
    ratios = [0.6, 0.8, 1.0, 1.3, 1.7, 2.2]
    try_windows = sorted(set(
        max(8, int(q_len * r)) for r in ratios
        if int(q_len * r) <= _MAX_LOOKBACK
    ))
    if verbose:
        print(f"  尝试窗口: {try_windows}")

    # ★ 预计算查询段
    query_pre = precompute_query(query_close)

    all_results = []
    completed = 0
    workers = min(8, max(2, __import__('multiprocessing').cpu_count()))

    def match_one(c):
        try:
            prices = get_price_series(c["code"], cache)
            if prices is None:
                return None
            best_score = -1
            best_result = None
            for w in try_windows:
                if len(prices) < w:
                    continue
                recent = prices[-w:]
                if w == q_len and len(query_close) == w:
                    if np.max(np.abs(recent - query_close)) < 1e-8:
                        continue
                r = compute_shape_score(query_close, recent, _query_pre=query_pre)
                if r["score"] > best_score:
                    best_score = r["score"]
                    best_result = {
                        "code": c["code"], "name": c["name"], "type": c["type"],
                        "score": round(r["score"] * 100, 1),
                        "contour_score": round(r["contour_score"] * 100, 1),
                        "skeleton_score": round(r["skeleton_score"] * 100, 1),
                        "dtw_score": round(r["dtw_score"] * 100, 1),
                        "match_days": w, "match_start": "最近", "match_end": f"{w}天",
                    }
            if best_score > 0.20:
                return best_result
        except Exception:
            pass
        return None

    with ThreadPoolExecutor(max_workers=workers) as executor:
        futures = {executor.submit(match_one, c): c for c in valid_candidates}
        for future in as_completed(futures):
            r = future.result()
            if r is not None:
                all_results.append(r)
            completed += 1
            # 每 batch_size 个结果 yield 一次
            if completed % batch_size == 0:
                all_results.sort(key=lambda x: x["score"], reverse=True)
                seen = set()
                deduped = []
                for rr in all_results:
                    if rr["code"] not in seen:
                        seen.add(rr["code"])
                        deduped.append(rr)
                yield deduped

    # 最终结果
    all_results.sort(key=lambda x: x["score"], reverse=True)
    seen = set()
    deduped = []
    for rr in all_results:
        if rr["code"] not in seen:
            seen.add(rr["code"])
            deduped.append(rr)
    yield deduped

    elapsed = _time.time() - start_time
    globals()['_last_elapsed'] = elapsed
    if verbose:
        print(f"✅ 纯形态当前选股完成: {len(deduped)} 结果, 耗时 {elapsed:.1f}s")


def search_shape_history(query_df: pd.DataFrame,
                         market: str = "all",
                         max_candidates: int = 500,
                         batch_size: int = 50,
                         verbose: bool = True):
    """
    纯形态匹配 — 历史回测模式（生成器，逐批 yield 结果）。

    对候选标的全历史做滑动窗口匹配，每处理完 batch_size 个候选，
    yield 当前累计的 top 结果列表。

    返回: 生成器, 每次 yield [{"code", "name", "type", "score",
          "match_start", "match_end", "future_30d", "future_60d",
          "future_90d", ...}, ...]
    """
    import time as _time
    start_time = _time.time()
    query_close = query_df["close"].values.astype(float)
    q_len = len(query_close)

    cache = load_cache()
    candidates = init_candidate_pool()

    if market == "stock":
        candidates = [c for c in candidates if c["type"] == "stock"]
    elif market == "future":
        candidates = [c for c in candidates if c["type"] == "future"]

    # 限制候选数量
    if len(candidates) > max_candidates:
        # 无查询代码时按市值/成交量排序取前N只（simplified: 直接用列表前N只）
        import random
        random.seed(42)
        candidates = random.sample(candidates, max_candidates)

    if verbose:
        print(f"\n🧬 纯形态-历史回测: 查询段 {q_len}根K线, "
              f"候选池 {len(candidates)} 标的, 流式推送")

    # 滑动窗口配置
    # 减少窗口数以提速
    window_sizes = sorted(set(max(5, int(q_len * r)) for r in [1.0, 2.0]))

    all_results = []

    for batch_start in range(0, len(candidates), batch_size):
        batch_end = min(batch_start + batch_size, len(candidates))
        batch_candidates = candidates[batch_start:batch_end]
        batch_results = []

        for c in batch_candidates:
            prices = get_price_series(c["code"], cache)
            if prices is None or len(prices) < 10:
                continue

            n = len(prices)
            best_for_code = None
            best_score = -1

            for ws in window_sizes:
                if ws > n:
                    continue
                step = max(1, ws // 2)
                for i in range(0, n - ws + 1, step):
                    window_prices = prices[i:i + ws]

                    r = compute_shape_score(query_close, window_prices)
                    if r["score"] > best_score and r["score"] > 0.30:
                        best_score = r["score"]

                        # 计算匹配段之后 30/60/90 天的实际涨跌幅
                        future_30d = future_60d = future_90d = None
                        for horizon in [30, 60, 90]:
                            fut_end = min(i + ws + horizon, n)
                            fut_prices = prices[i + ws:fut_end]
                            if len(fut_prices) >= max(3, horizon * 0.5) and fut_prices[0] > 0:
                                ret = round((fut_prices[-1] / fut_prices[0] - 1) * 100, 1)
                            else:
                                ret = None
                            if horizon == 30:
                                future_30d = ret
                            elif horizon == 60:
                                future_60d = ret
                            else:
                                future_90d = ret

                        best_for_code = {
                            "code": c["code"],
                            "name": c["name"],
                            "type": c["type"],
                            "score": round(r["score"] * 100, 1),
                            "contour_score": round(r["contour_score"] * 100, 1),
                            "skeleton_score": round(r["skeleton_score"] * 100, 1),
                            "dtw_score": round(r["dtw_score"] * 100, 1),
                            "match_days": ws,
                            "match_start": str(i),
                            "match_end": str(i + ws - 1),
                            "window_size": ws,
                            "start_idx": i,
                            "end_idx": i + ws - 1,
                            "future_30d": future_30d,
                            "future_60d": future_60d,
                            "future_90d": future_90d,
                        }

            if best_for_code:
                batch_results.append(best_for_code)

            # 让出 GIL：每处理完一个候选标的就短暂释放，避免饿死 async 事件循环
            time.sleep(0)

        # 合并并排序
        all_results.extend(batch_results)
        all_results.sort(key=lambda x: x["score"], reverse=True)

        # 去重（保留每只标的最佳匹配）
        seen = set()
        deduped = []
        for r in all_results:
            if r["code"] not in seen:
                seen.add(r["code"])
                deduped.append(r)

        yield deduped  # 每次 yield 当前累计的所有去重结果

    elapsed = _time.time() - start_time
    if verbose:
        print(f"✅ 纯形态历史回测完成: {len(deduped)} 结果, 耗时 {elapsed:.1f}s")


def compute_macd_series(prices: np.ndarray, fast: int = 12, slow: int = 26, sig: int = 9):
    """从价格序列计算 MACD 的 DIF、DEA 和柱状图"""
    n = len(prices)
    if n < slow:
        return np.zeros(n), np.zeros(n), np.zeros(n)

    def ema(data, period):
        k = 2.0 / (period + 1)
        result = np.zeros(len(data))
        result[0] = data[0]
        for i in range(1, len(data)):
            result[i] = data[i] * k + result[i-1] * (1 - k)
        return result

    ema_fast = ema(prices, fast)
    ema_slow = ema(prices, slow)
    dif = ema_fast - ema_slow
    dea = ema(dif, sig)
    hist = (dif - dea) * 2
    return dif, dea, hist


def _macd_features(dif: np.ndarray, dea: np.ndarray, hist: np.ndarray) -> dict:
    """提取 MACD 曲线的专属形态特征"""
    n = len(dif)
    if n < 2:
        return {"direction": 0, "dif_vol": 0, "hist_trend": 0,
                "zero_cross": 0, "signal_cross": 0}

    dif_change = dif[-1] - dif[0]
    direction = 1 if dif_change > 1e-8 else (-1 if dif_change < -1e-8 else 0)
    dif_vol = float(np.std(dif)) if n > 1 else 0.0

    seg = max(1, n // 5)
    hist_trend = 1 if np.mean(hist[-seg:]) > np.mean(hist[:seg]) else \
                 (-1 if np.mean(hist[-seg:]) < np.mean(hist[:seg]) else 0)

    zero_cross = 0
    for i in range(1, n):
        if (dif[i-1] <= 0 and dif[i] > 0) or (dif[i-1] >= 0 and dif[i] < 0):
            zero_cross += 1

    signal_cross = 0
    for i in range(1, n):
        if (dif[i-1] <= dea[i-1] and dif[i] > dea[i]) or \
           (dif[i-1] >= dea[i-1] and dif[i] < dea[i]):
            signal_cross += 1

    return {"direction": direction, "dif_vol": round(dif_vol, 6),
            "hist_trend": hist_trend, "zero_cross": zero_cross,
            "signal_cross": signal_cross}


def _macd_feature_similarity(qf: dict, cf: dict) -> float:
    """比较两组 MACD 特征的相似度 (0~1)"""
    s = 0.0
    if qf["direction"] == cf["direction"]:
        s += 0.30 if qf["direction"] != 0 else 0.10
    if qf["hist_trend"] == cf["hist_trend"] and qf["hist_trend"] != 0:
        s += 0.20
    if max(qf["dif_vol"], cf["dif_vol"]) > 1e-8:
        s += (min(qf["dif_vol"], cf["dif_vol"]) / max(qf["dif_vol"], cf["dif_vol"])) * 0.20
    zc_diff = abs(qf["zero_cross"] - cf["zero_cross"])
    s += max(0, 1.0 - zc_diff / max(5, qf["zero_cross"] + 1)) * 0.15
    sc_diff = abs(qf["signal_cross"] - cf["signal_cross"])
    s += max(0, 1.0 - sc_diff / max(5, qf["signal_cross"] + 1)) * 0.15
    return s


def search_macd(query_df: pd.DataFrame,
                top_n: int = 20,
                market: str = "all",
                query_code: str = None,
                period: str = "daily",
                verbose: bool = True) -> list[dict]:
    """
    MACD 形态相似搜索 —— 纯 MACD 曲线匹配，不混入价格特征
    """
    from data_fetcher import fetch_stock_kline, fetch_future_kline

    start_time = time.time()
    query_len = len(query_df)
    query_close = query_df["close"].values.astype(float)

    q_dif, q_dea, q_hist = compute_macd_series(query_close)
    q_dif_norm = zscore_normalize(q_dif)
    q_hist_norm = zscore_normalize(q_hist)
    q_macd_feats = _macd_features(q_dif, q_dea, q_hist)

    candidates = init_candidate_pool()
    if market == "stock":
        candidates = [c for c in candidates if c["type"] == "stock"]
    elif market == "future":
        candidates = [c for c in candidates if c["type"] == "future"]

    if query_code:
        candidates = [c for c in candidates if c["code"] != query_code]

    is_intraday = period in ("1min", "5min", "30min", "60min")

    if market != "future" and not is_intraday and len(candidates) > 300:
        if query_code:
            candidates = _daily_prefilter(query_code, min(query_len, 30), candidates, 300)

    if verbose:
        print(f"\n📊 MACD形态搜索 ({'分钟' if is_intraday else '日线'}): {len(candidates)} 只候选")
        print(f"  查询: 方向={q_macd_feats['direction']} 柱趋势={q_macd_feats['hist_trend']} "
              f"零轴穿={q_macd_feats['zero_cross']} 金死叉={q_macd_feats['signal_cross']}")

    results = []
    workers = min(8, max(3, __import__('multiprocessing').cpu_count()))
    cache = load_cache() if not is_intraday else None
    fetch_count = 0
    fail_count = 0

    def match_one(c):
        nonlocal fetch_count, fail_count
        try:
            if is_intraday:
                if c["type"] == "future":
                    df = fetch_future_kline(c["code"], period=period)
                else:
                    df = fetch_stock_kline(c["code"], period=period)
                fetch_count += 1
                if df is None or len(df) < max(query_len, 26):
                    return None
                close = df["close"].values[-query_len:].astype(float)
                dates = df["date"].values[-query_len:]
                def _fmt(ts):
                    try:
                        return pd.Timestamp(ts).strftime('%Y-%m-%d %H:%M')
                    except Exception:
                        return str(ts)[:19]
                ts_start = _fmt(dates[0])
                ts_end = _fmt(dates[-1])
            else:
                prices = get_price_series(c["code"], cache)
                if prices is None or len(prices) < max(query_len, 26):
                    return None
                close = prices[-query_len:]
                ts_start = "最近"
                ts_end = f"{query_len}天"

            if np.std(close) < 1e-8:
                return None

            c_dif, c_dea, c_hist = compute_macd_series(close)
            c_dif_norm = zscore_normalize(c_dif)
            c_hist_norm = zscore_normalize(c_hist)

            dtw_dist = compute_dtw_distance(q_dif_norm, c_dif_norm)
            pearson_dif = compute_pearson_correlation(q_dif_norm, c_dif_norm)
            pearson_hist = compute_pearson_correlation(q_hist_norm, c_hist_norm)
            if np.isnan(pearson_dif): pearson_dif = 0
            if np.isnan(pearson_hist): pearson_hist = 0

            c_macd_feats = _macd_features(c_dif, c_dea, c_hist)
            feat_sim = _macd_feature_similarity(q_macd_feats, c_macd_feats)

            # 纯 MACD 评分：DTW(45%) + DIF相关(25%) + 柱相关(15%) + MACD特征(15%)
            dtw_score = max(0, 1.0 - dtw_dist / 10.0)
            score = (dtw_score * 0.45 + max(0, pearson_dif) * 0.25 +
                     max(0, pearson_hist) * 0.15 + feat_sim * 0.15)

            if score > 0.15:
                return {
                    "code": c["code"], "name": c["name"], "type": c["type"],
                    "score": round(score * 100, 1),
                    "dtw_dist": round(dtw_dist, 4),
                    "pearson_corr": round(pearson_dif, 3),
                    "match_days": query_len,
                    "match_start": str(ts_start),
                    "match_end": str(ts_end),
                }
        except Exception:
            fail_count += 1
        return None

    with ThreadPoolExecutor(max_workers=workers) as executor:
        futures = {executor.submit(match_one, c): c for c in candidates}
        for future in as_completed(futures):
            r = future.result()
            if r is not None:
                results.append(r)

    results.sort(key=lambda x: x["score"], reverse=True)
    seen = set()
    final = []
    for r in results:
        if r["code"] not in seen:
            seen.add(r["code"])
            final.append(r)
        if len(final) >= top_n:
            break

    elapsed = time.time() - start_time
    globals()['_last_elapsed'] = elapsed
    if verbose:
        skip_info = f", 失败 {fail_count}" if fail_count > 0 else ""
        print(f"✅ MACD匹配完成: 结果 {len(final)}, 耗时 {elapsed:.1f}s{skip_info}")

    return final
