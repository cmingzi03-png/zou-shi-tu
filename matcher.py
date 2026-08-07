"""
K线形态相似匹配引擎

核心算法:
1. z-score 归一化消除价格尺度差异
2. 趋势+波动率粗筛，将候选集从数千缩到数百
3. DTW (带 Sakoe-Chiba 带宽约束) 精细匹配，支持不同长度的序列对齐
4. 综合 K 线实体/影线特征进行排序
"""
import numpy as np
import pandas as pd
from typing import Tuple, Optional
from fastdtw import fastdtw
from scipy.spatial.distance import euclidean
from scipy import stats

# dtaidistance（含 Sakoe-Chiba 带宽约束的精确 DTW），安装失败则降级 fastdtw
try:
    from dtaidistance import dtw as _dtw_lib
    _HAS_DTAIDISTANCE = True
except ImportError:
    _HAS_DTAIDISTANCE = False


# ============================================================
#  归一化 & 特征提取
# ============================================================

def zscore_normalize(series: np.ndarray) -> np.ndarray:
    """
    Z-score 标准化: (x - mean) / std
    消除绝对价格水平差异，保留走势形态
    """
    s = np.asarray(series, dtype=float)
    std = np.std(s)
    if std < 1e-10:
        return np.zeros_like(s)
    return (s - np.mean(s)) / std


def minmax_normalize(series: np.ndarray) -> np.ndarray:
    """
    Min-Max 标准化到 [0, 1]
    """
    s = np.asarray(series, dtype=float)
    mn, mx = np.min(s), np.max(s)
    if mx - mn < 1e-10:
        return np.zeros_like(s)
    return (s - mn) / (mx - mn)


def compute_returns(close: np.ndarray) -> np.ndarray:
    """计算对数收益率序列"""
    return np.diff(np.log(np.maximum(close, 1e-10)))


def segment_features(klines: pd.DataFrame) -> dict:
    """
    提取一段 K 线的特征用于粗筛

    参数:
        klines: 包含 open, high, low, close 列的 DataFrame

    返回: 特征字典
    """
    close = klines["close"].values.astype(float)
    high = klines["high"].values.astype(float)
    low = klines["low"].values.astype(float)
    open_ = klines["open"].values.astype(float)

    n = len(close)

    # ---- 趋势特征 ----
    returns = np.diff(close) / np.maximum(close[:-1], 1e-10)
    total_return = (close[-1] / close[0]) - 1 if close[0] > 0 else 0
    up_ratio = np.sum(returns > 0) / max(n - 1, 1)  # 上涨天数占比

    # 趋势方向: 1=上涨  -1=下跌  0=震荡
    if total_return > 0.05:
        direction = 1
    elif total_return < -0.05:
        direction = -1
    else:
        direction = 0

    # ---- 波动率特征 ----
    daily_vol = np.std(returns) if len(returns) > 0 else 0  # 日收益率波动
    price_range = (np.max(high) - np.min(low)) / np.mean(close)  # 价格振幅

    # ---- K线形态特征 ----
    bodies = np.abs(close - open_)
    shadows_upper = high - np.maximum(open_, close)
    shadows_lower = np.minimum(open_, close) - low
    total_ranges = high - low

    # 实体占比
    body_ratios = np.divide(bodies, total_ranges,
                            out=np.zeros_like(bodies), where=(total_ranges > 1e-10))
    avg_body_ratio = np.mean(body_ratios)

    # 影线占比
    upper_shadow_ratios = np.divide(shadows_upper, total_ranges,
                                    out=np.zeros_like(shadows_upper),
                                    where=(total_ranges > 1e-10))
    lower_shadow_ratios = np.divide(shadows_lower, total_ranges,
                                    out=np.zeros_like(shadows_lower),
                                    where=(total_ranges > 1e-10))

    # ---- 转折点数量 ----
    turning_points = count_turning_points(close)

    return {
        "direction": direction,
        "total_return": total_return,
        "up_ratio": up_ratio,
        "daily_vol": daily_vol,
        "price_range": price_range,
        "avg_body_ratio": avg_body_ratio,
        "avg_upper_shadow": np.mean(upper_shadow_ratios),
        "avg_lower_shadow": np.mean(lower_shadow_ratios),
        "turning_points": turning_points,
        "length": n,
    }


def count_turning_points(series: np.ndarray, min_change: float = 0.02) -> int:
    """
    计算价格序列的转折点（局部极值点）数量
    min_change: 最小变化幅度，过滤小波动噪音

    返回: 转折点个数
    """
    s = np.asarray(series, dtype=float)
    n = len(s)
    if n < 3:
        return 0

    peaks, valleys = 0, 0
    for i in range(1, n - 1):
        if s[i] > s[i - 1] and s[i] > s[i + 1]:
            # 局部高点
            left_change = abs(s[i] - s[i - 1]) / max(abs(s[i - 1]), 1e-10)
            right_change = abs(s[i] - s[i + 1]) / max(abs(s[i + 1]), 1e-10)
            if max(left_change, right_change) > min_change:
                peaks += 1
        elif s[i] < s[i - 1] and s[i] < s[i + 1]:
            # 局部低点
            left_change = abs(s[i] - s[i - 1]) / max(abs(s[i - 1]), 1e-10)
            right_change = abs(s[i] - s[i + 1]) / max(abs(s[i + 1]), 1e-10)
            if max(left_change, right_change) > min_change:
                valleys += 1

    return peaks + valleys


# ============================================================
#  DTW 匹配
# ============================================================

def compute_dtw_distance(seq1: np.ndarray, seq2: np.ndarray,
                         window: float = 0.15) -> float:
    """
    计算两个序列的 DTW 距离（带 Sakoe-Chiba 带宽约束）。

    参数:
        seq1, seq2: 一维归一化序列
        window: 带宽比例 (0~1)，限制对齐路径在矩阵对角线附近。
                值越小约束越紧，0.15 = 对角线 ±15% 带宽。

    返回: DTW 距离（越小越相似），已按长度归一化

    引擎: dtaidistance（精确 C 实现 + window 约束），
          安装失败时自动降级 fastdtw（无约束兼容模式）。
    """
    s1 = np.asarray(seq1, dtype=float).ravel()
    s2 = np.asarray(seq2, dtype=float).ravel()
    max_len = max(len(s1), len(s2))

    if _HAS_DTAIDISTANCE:
        w = max(3, int(max_len * window))
        dist = _dtw_lib.distance(s1, s2, window=w)
        return dist / max_len

    # fallback: fastdtw 无窗口约束（行为与旧版一致）
    dtw_dist, _ = fastdtw(
        s1.reshape(-1, 1), s2.reshape(-1, 1), dist=euclidean
    )
    return dtw_dist / max_len


def compute_pearson_correlation(seq1: np.ndarray, seq2: np.ndarray) -> float:
    """
    计算皮尔逊相关系数（需要等长序列）
    返回: [-1, 1]，越大越相似
    """
    # 如果不等长，对较短的做线性插值
    if len(seq1) != len(seq2):
        target_len = max(len(seq1), len(seq2))
        if len(seq1) < target_len:
            seq1 = np.interp(np.linspace(0, 1, target_len),
                             np.linspace(0, 1, len(seq1)), seq1)
        if len(seq2) < target_len:
            seq2 = np.interp(np.linspace(0, 1, target_len),
                             np.linspace(0, 1, len(seq2)), seq2)

    corr, _ = stats.pearsonr(seq1, seq2)
    return 0.0 if np.isnan(corr) else corr


# ============================================================
#  相似度综合评分
# ============================================================

def compute_similarity_score(dtw_dist: float,
                             pearson_corr: float,
                             query_features: dict,
                             candidate_features: dict) -> float:
    """
    综合 DTW 距离和特征相似度，给出 0-1 的评分

    参数:
        dtw_dist: DTW 距离
        pearson_corr: 皮尔逊相关系数
        query_features: 查询段的特征
        candidate_features: 候选段的特征

    返回: 相似度分数 (0-1, 越高越相似)
    """
    # DTW 距离 → 相似度（使用指数衰减）
    dtw_score = np.exp(-dtw_dist * 3)

    # 皮尔逊相关 → 映射到 [0, 1]
    corr_score = (pearson_corr + 1) / 2

    # 特征加权得分
    feature_score = 0.0
    weights_total = 0.0

    # 趋势方向必须一致
    if query_features["direction"] != candidate_features["direction"]:
        return 0.0

    # 波动率差异
    vol_diff = abs(query_features["daily_vol"] -
                   candidate_features["daily_vol"])
    vol_score = np.exp(-vol_diff * 50)
    feature_score += vol_score * 0.15
    weights_total += 0.15

    # 实体占比差异
    body_diff = abs(query_features["avg_body_ratio"] -
                    candidate_features["avg_body_ratio"])
    body_score = 1.0 - min(body_diff, 1.0)
    feature_score += body_score * 0.10
    weights_total += 0.10

    # 转折点数量差异
    tp_diff = abs(query_features["turning_points"] -
                  candidate_features["turning_points"])
    tp_score = np.exp(-tp_diff * 0.3)
    feature_score += tp_score * 0.10
    weights_total += 0.10

    if weights_total > 0:
        feature_score /= weights_total

    # 综合得分
    score = 0.55 * dtw_score + 0.25 * corr_score + 0.20 * feature_score
    return float(score)


# ============================================================
#  滑动窗口搜索
# ============================================================

def sliding_window_match(query_df: pd.DataFrame,
                         candidate_df: pd.DataFrame,
                         top_n: int = 20) -> list[dict]:
    """
    在候选股票的完整历史中，用滑动窗口寻找与查询段最相似的片段

    参数:
        query_df: 查询的 K 线数据
        candidate_df: 候选股票的全部 K 线数据
        top_n: 返回前 N 个匹配

    返回: [{score, start_date, end_date, dtw_dist, pearson_corr}, ...]
    """
    query_len = len(query_df)
    cand_len = len(candidate_df)

    if cand_len < query_len:
        return []

    # 查询序列特征
    query_close = zscore_normalize(query_df["close"].values)
    query_features = segment_features(query_df)

    results = []
    window = query_len

    # 滑动窗口
    for i in range(0, cand_len - window + 1, max(1, window // 4)):
        segment = candidate_df.iloc[i:i + window]

        # ---- 粗筛: 趋势方向 ----
        seg_return = (segment["close"].values[-1] /
                      max(segment["close"].values[0], 1e-10)) - 1
        q_dir = query_features["direction"]
        if q_dir == 1 and seg_return < -0.03:
            continue
        if q_dir == -1 and seg_return > 0.03:
            continue

        # ---- DTW 精细匹配 ----
        seg_close = zscore_normalize(segment["close"].values)
        dtw_dist = compute_dtw_distance(query_close, seg_close)

        # ---- 皮尔逊相关 ----
        pearson_corr = compute_pearson_correlation(query_close, seg_close)

        # ---- 特征 ----
        seg_features = segment_features(segment)

        # ---- 综合得分 ----
        score = compute_similarity_score(
            dtw_dist, pearson_corr, query_features, seg_features
        )

        if score > 0.3:  # 过滤太低分的
            results.append({
                "score": score,
                "dtw_dist": dtw_dist,
                "pearson_corr": pearson_corr,
                "start_idx": i,
                "end_idx": i + window - 1,
                "start_date": str(candidate_df.iloc[i]["date"])[:10],
                "end_date": str(candidate_df.iloc[i + window - 1]["date"])[:10],
            })

    # 排序去重（相邻窗口去重）
    results.sort(key=lambda x: x["score"], reverse=True)

    filtered = []
    seen_ranges = []
    for r in results:
        # 检查是否与已有结果重叠太多
        overlap = False
        for s, e in seen_ranges:
            overlap_ratio = (min(r["end_idx"], e) - max(r["start_idx"], s)) / \
                            (r["end_idx"] - r["start_idx"])
            if overlap_ratio > 0.5:
                overlap = True
                break
        if not overlap:
            filtered.append(r)
            seen_ranges.append((r["start_idx"], r["end_idx"]))
        if len(filtered) >= top_n:
            break

    return filtered


# ============================================================
#  全市场搜索
# ============================================================

def search_similar(query_df: pd.DataFrame,
                   candidate_pool: dict,
                   top_n: int = 20,
                   verbose: bool = True) -> list[dict]:
    """
    在候选池中搜索与 query 最相似的走势片段

    参数:
        query_df: 查询的 K 线 DataFrame（open/high/low/close/volume）
        candidate_pool: {code: DataFrame} 候选池
        top_n: 返回前 N
        verbose: 是否打印进度

    返回: [{code, name, score, dtw_dist, start_date, end_date, ...}]
    """
    query_features = segment_features(query_df)
    all_results = []

    for i, (code, cand_df) in enumerate(candidate_pool.items()):
        if len(cand_df) < len(query_df):
            continue

        matches = sliding_window_match(query_df, cand_df, top_n=3)
        for m in matches:
            all_results.append({
                "code": code,
                "score": m["score"],
                "dtw_dist": m["dtw_dist"],
                "pearson_corr": m["pearson_corr"],
                "start_date": m["start_date"],
                "end_date": m["end_date"],
            })

        if verbose and (i + 1) % 100 == 0:
            print(f"  已搜索: {i+1}/{len(candidate_pool)}")

    # 全局排序
    all_results.sort(key=lambda x: x["score"], reverse=True)
    return all_results[:top_n]
