#!/usr/bin/env python3
"""
纯形态匹配算法 — 不受K线根数限制的走势形状相似度计算

核心思路:
1. 去趋势 + z-score 预处理 → 消除基线漂移
2. 重采样到固定维度 → 消除K线根数差异
3. 提取价格结构骨架（峰谷序列 + 邻域斜率） → 捕捉形态的本质结构
4. 三步评分: 轮廓(30%) + 骨架(40%) + DDTW(30%)

与 matcher.py 的关系: 复用其 zscore_normalize、compute_dtw_distance、count_turning_points
"""
import numpy as np
from scipy.signal import find_peaks
from scipy.signal import detrend as _scipy_detrend

import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).parent))
from matcher import zscore_normalize, compute_dtw_distance


# ============================================================
#  0. 预处理 & DDTW — 导数域匹配 + 去趋势 + 趋势门控
# ============================================================

def preprocess(prices: np.ndarray) -> tuple:
    """
    预处理流水线：去趋势 → z-score 归一化；同时返回趋势斜率供门控。

    返回: (处理后的序列, 趋势斜率)
      - 序列: detrend + zscore 归一化
      - slope: 原始序列 zscore 后的线性回归斜率，跨标的可比
    """
    s = np.asarray(prices, dtype=float)
    if len(s) < 3:
        return zscore_normalize(s), 0.0

    # 趋势斜率（在 zscore 上算，跨标的可比）
    normed = zscore_normalize(s)
    x = np.arange(len(normed))
    slope = float(np.polyfit(x, normed, 1)[0])

    # 去趋势 + 归一化
    detrended = _scipy_detrend(s)
    return zscore_normalize(detrended), slope


def compute_ddtw_distance(seq1: np.ndarray, seq2: np.ndarray,
                          window: float = 0.10) -> float:
    """
    导数域 DTW (DDTW) + Sakoe-Chiba 带宽约束。

    先对序列求一阶差分，再做带约束 DTW。匹配的是"变化速率"而非"绝对价格"，
    天然免疫基线漂移。

    window: 带宽比例，默认 0.10（导数域对齐通常更紧）
    """
    s1 = np.asarray(seq1, dtype=float)
    s2 = np.asarray(seq2, dtype=float)
    d1 = np.diff(s1, prepend=s1[0])
    d2 = np.diff(s2, prepend=s2[0])
    d1_norm = zscore_normalize(d1)
    d2_norm = zscore_normalize(d2)
    return compute_dtw_distance(d1_norm, d2_norm, window=window)


# ============================================================
#  1. 重采样 — 消除K线根数差异
# ============================================================

def resample_to_fixed_dim(series: np.ndarray, target_dim: int = 128) -> np.ndarray:
    """
    将任意长度的价格序列通过线性插值重采样到固定维度。

    输入: 原始价格数组（已归一化） (len=N)
    输出: target_dim 长度的等间距数组

    示例: 20根K线 → 128点, 80根K线 → 128点
    """
    s = np.asarray(series, dtype=float)
    if len(s) < 2:
        return np.full(target_dim, s[0] if len(s) == 1 else 0.0)
    if len(s) == target_dim:
        return s.copy()
    x_old = np.linspace(0, 1, len(s))
    x_new = np.linspace(0, 1, target_dim)
    return np.interp(x_new, x_old, s)


# ============================================================
#  2. 形状描述符 — 涨跌方向的轮廓向量
# ============================================================

def shape_descriptor(norm_series: np.ndarray) -> np.ndarray:
    """
    对已归一化的序列取一阶差分（变化率），再归一化为单位向量。

    这个向量表示"价格在每个时间步的涨跌方向与幅度比例"，
    构成了形态的核心轮廓特征。

    返回: 单位向量，可直接用余弦相似度比较
    """
    s = np.asarray(norm_series, dtype=float)
    if len(s) < 2:
        return np.zeros(1)
    grad = np.gradient(s)
    norm = np.linalg.norm(grad)
    if norm < 1e-10:
        return grad
    return grad / norm


def compute_cosine_similarity(vec1: np.ndarray, vec2: np.ndarray) -> float:
    """
    余弦相似度，返回 [0, 1]（1 = 完全相同方向）
    内部会处理维度不匹配（截断到较短长度）
    """
    a, b = np.asarray(vec1, dtype=float), np.asarray(vec2, dtype=float)
    if len(a) != len(b):
        min_len = min(len(a), len(b))
        a, b = a[:min_len], b[:min_len]
    dot = np.dot(a, b)
    na, nb = np.linalg.norm(a), np.linalg.norm(b)
    if na < 1e-12 or nb < 1e-12:
        return 1.0 if na < 1e-12 and nb < 1e-12 else 0.0
    return max(0.0, (dot / (na * nb) + 1.0) / 2.0)  # [-1,1] → [0,1]


# ============================================================
#  3. 结构骨架 — 峰谷序列提取与对齐
# ============================================================

def extract_skeleton(norm_series: np.ndarray,
                     min_prominence: float = 0.05) -> list[dict]:
    """
    提取价格序列的结构骨架：按顺序排列的显著峰和谷。

    使用 scipy.signal.find_peaks 检测局部极值，用 prominence 过滤噪音。
    位置归一化到 [0, 1] 区间。

    返回: [
        {"type": "peak"|"valley", "pos": 0~1 相对位置,
         "value": 归一化值, "idx": 原始索引, "prominence": float},
        ... 按 pos 升序排列
    ]

    当序列太短（< 5 点）无法可靠提取时返回空列表。
    """
    s = np.asarray(norm_series, dtype=float)
    n = len(s)
    if n < 5:
        return []

    # 找峰: prominence 至少为序列标准差的 min_prominence 倍
    # 0.12 的阈值在过滤噪音的同时保留平缓曲线的中等转折点
    prominence_threshold = max(min_prominence, np.std(s) * 0.12)
    peaks, peak_props = find_peaks(s, prominence=prominence_threshold)
    valleys, valley_props = find_peaks(-s, prominence=prominence_threshold)

    points = []
    for idx in peaks:
        points.append({
            "type": "peak",
            "pos": idx / max(n - 1, 1),
            "value": float(s[idx]),
            "idx": int(idx),
            "prominence": float(peak_props["prominences"][list(peaks).index(idx)]),
        })
    for idx in valleys:
        points.append({
            "type": "valley",
            "pos": idx / max(n - 1, 1),
            "value": float(s[idx]),
            "idx": int(idx),
            "prominence": float(valley_props["prominences"][list(valleys).index(idx)]),
        })

    points.sort(key=lambda p: p["pos"])

    # 合并连续同类型的点（保留 prominence 更高的）
    if len(points) > 1:
        merged = [points[0]]
        for p in points[1:]:
            if p["type"] == merged[-1]["type"]:
                if p["prominence"] > merged[-1]["prominence"]:
                    merged[-1] = p
            else:
                merged.append(p)
        points = merged

    # ★ 补充邻域特征: 斜率、跨度比
    for i, p in enumerate(points):
        # 左邻域斜率
        if i > 0:
            prev = points[i - 1]
            seg_len = max(1, p["idx"] - prev["idx"])
            p["left_slope"] = float(
                (p["value"] - prev["value"]) / seg_len
            )
        else:
            p["left_slope"] = 0.0
        # 右邻域斜率
        if i < len(points) - 1:
            nxt = points[i + 1]
            seg_len = max(1, nxt["idx"] - p["idx"])
            p["right_slope"] = float(
                (nxt["value"] - p["value"]) / seg_len
            )
        else:
            p["right_slope"] = 0.0
        # 前后跨度比
        left_span = p["idx"] - (points[i - 1]["idx"] if i > 0 else 0)
        right_span = ((points[i + 1]["idx"] if i < len(points) - 1 else n - 1)
                      - p["idx"])
        p["span_ratio"] = float(left_span / max(1, right_span))

    return points
def align_skeletons(skel1: list[dict], skel2: list[dict],
                    position_tolerance: float = 0.15) -> float:
    """
    对齐两个骨架序列，返回 0~1 的结构骨架相似度得分。

    算法（贪心匹配）:
    1. 遍历较短骨架的每个点
    2. 在较长骨架中找最近同类型点（位置差 < position_tolerance）
    3. 匹配得分 = 1 - |mag1 - mag2| / max(|mag1|, |mag2|)
    4. 未匹配点产生惩罚

    返回: 0~1（1 = 完全相同结构）
    """
    if not skel1 or not skel2:
        return 0.5  # 无法判断，给中性分

    # 以较短者作为查询方
    if len(skel1) > len(skel2):
        skel1, skel2 = skel2, skel1

    total = len(skel1)
    matched = 0
    match_score_sum = 0.0
    used = set()  # 较长骨架中已匹配的索引

    for p1 in skel1:
        best_j = -1
        best_dist = float("inf")
        for j, p2 in enumerate(skel2):
            if j in used:
                continue
            if p1["type"] != p2["type"]:
                continue
            dist = abs(p1["pos"] - p2["pos"])
            if dist < position_tolerance and dist < best_dist:
                best_dist = dist
                best_j = j

        if best_j >= 0:
            used.add(best_j)
            p2 = skel2[best_j]
            # 幅度相似度
            mag_max = max(abs(p1["value"]), abs(p2["value"]), 1e-10)
            mag_sim = 1.0 - min(1.0, abs(p1["value"] - p2["value"]) / mag_max)
            # 位置匹配度
            pos_sim = 1.0 - best_dist / position_tolerance
            # ★ 斜率相似度（区分圆弧 vs 尖锐：圆弧斜率小，V形斜率大）
            slope_sim = 1.0
            if "left_slope" in p1 and "left_slope" in p2:
                s1, s2 = abs(p1["left_slope"]), abs(p2["left_slope"])
                if max(s1, s2) > 1e-10:
                    slope_sim = min(s1, s2) / max(s1, s2)
            # ★ 跨度比相似度（区分对称 vs 不对称）
            span_sim = 1.0
            if "span_ratio" in p1 and "span_ratio" in p2:
                r1, r2 = p1["span_ratio"], p2["span_ratio"]
                if max(r1, r2) > 1e-10:
                    span_sim = min(r1, r2) / max(r1, r2)
            # 综合: 幅度 0.35 + 位置 0.25 + 斜率 0.25 + 跨度 0.15
            match_score_sum += (mag_sim * 0.35 + pos_sim * 0.25 +
                               slope_sim * 0.25 + span_sim * 0.15)
            matched += 1

    if total == 0:
        return 0.5

    match_ratio = matched / total
    avg_match_score = match_score_sum / max(matched, 1)

    # 未匹配率惩罚
    penalty = (total - matched) / total * 0.5

    return avg_match_score * match_ratio - penalty


# ============================================================
#  4. 综合形态评分 — 三步模型
# ============================================================

def precompute_query(query_prices: np.ndarray) -> dict:
    """预计算查询段的中间结果，避免对每个候选重复计算"""
    q = np.asarray(query_prices, dtype=float)
    q_norm, q_slope = preprocess(q)
    q_resampled = resample_to_fixed_dim(q_norm, target_dim=128)
    q_desc = shape_descriptor(q_resampled)
    q_skel = extract_skeleton(q_norm)
    return {
        "prices": q,
        "norm": q_norm,
        "slope": q_slope,
        "resampled": q_resampled,
        "desc": q_desc,
        "skeleton": q_skel,
        "len": len(q),
    }


def compute_shape_score(query_prices: np.ndarray,
                        candidate_prices: np.ndarray,
                        scale_penalty_enabled: bool = False,
                        trend_gating: bool = False,
                        _query_pre: dict = None) -> dict:
    """
    纯形态三步评分（v2 优化版），不受K线根数约束:

    1. 去趋势 + z-score 预处理 → 消除基线漂移
    2. 形状轮廓 (30%): 重采样到 128 维 → 形状描述符 → 余弦相似度
    3. 结构骨架 (40%): 峰谷序列 + 邻域斜率 → 贪心对齐 → 结构得分
    4. 细节纹理 (30%): DDTW（导数域 DTW + Sakoe-Chiba 带宽约束）

    趋势门控(可选): trend_gating=True 且查询/候选斜率符号相反时总分 ×0.7（纯形态模式默认关闭）。
    时间尺度软惩罚(默认关闭): 重采样到 128 维已处理长度差异，无需额外惩罚。

    返回: {
        "score": 0~1 综合得分,
        "contour_score": 0~1,
        "skeleton_score": 0~1,
        "dtw_score": 0~1,
        "scale_ratio": float,
        "scale_penalty": float,
    }
    """
    q = np.asarray(query_prices, dtype=float)
    c = np.asarray(candidate_prices, dtype=float)

    if len(q) < 3 or len(c) < 3:
        return {"score": 0.0, "contour_score": 0.0, "skeleton_score": 0.5,
                "dtw_score": 0.0, "scale_ratio": 1.0, "scale_penalty": 0.0}

    q_len, c_len = len(q), len(c)

    # ★ 如果有预计算数据，跳过查询端的预处理
    if _query_pre is not None:
        q_norm = _query_pre["norm"]
        q_slope = _query_pre["slope"]
        q_resampled = _query_pre["resampled"]
        q_desc = _query_pre["desc"]
        q_skel = _query_pre["skeleton"]
    else:
        q_norm, q_slope = preprocess(q)
        q_resampled = resample_to_fixed_dim(q_norm, target_dim=128)
        q_desc = shape_descriptor(q_resampled)
        q_skel = extract_skeleton(q_norm)

    # 候选端预处理
    c_norm, c_slope = preprocess(c)

    # ---- 趋势门控（仅价格匹配模式开启，纯形态匹配关闭） ----
    trend_penalty = 1.0
    if trend_gating:
        _SLOPE_THRESHOLD = 0.003
        if (abs(q_slope) > _SLOPE_THRESHOLD and abs(c_slope) > _SLOPE_THRESHOLD
                and q_slope * c_slope < 0):
            trend_penalty = 0.70

    # ---- 1. 形状轮廓 (30%) ----
    c_resampled = resample_to_fixed_dim(c_norm, target_dim=128)
    c_desc = shape_descriptor(c_resampled)
    contour_score = compute_cosine_similarity(q_desc, c_desc)

    # ---- 2. 结构骨架 (40%) ----
    if q_len < 10:
        skel_weight, contour_weight, dtw_weight = 0.25, 0.40, 0.35
    else:
        skel_weight, contour_weight, dtw_weight = 0.40, 0.30, 0.30

    c_skel = extract_skeleton(c_norm)
    skeleton_score = align_skeletons(q_skel, c_skel)

    # ---- 3. DDTW (30%) ----
    dtw_dist = compute_ddtw_distance(q_resampled, c_resampled, window=0.10)
    dtw_score = float(np.exp(-dtw_dist * 3))

    # ---- 综合得分 ----
    score = (contour_weight * contour_score +
             skel_weight * skeleton_score +
             dtw_weight * dtw_score)

    # ---- 趋势门控 ----
    score *= trend_penalty

    # ---- 时间尺度软惩罚 ----
    scale_ratio = c_len / max(q_len, 1)
    scale_penalty = 0.0
    if scale_penalty_enabled and (scale_ratio > 5 or scale_ratio < 0.2):
        scale_penalty = min(0.10, abs(np.log2(scale_ratio)) * 0.02)
        score *= (1.0 - scale_penalty)

    score = max(0.0, min(1.0, float(score)))

    return {
        "score": score,
        "contour_score": round(contour_score, 4),
        "skeleton_score": round(skeleton_score, 4),
        "dtw_score": round(dtw_score, 4),
        "scale_ratio": round(scale_ratio, 2),
        "scale_penalty": round(scale_penalty, 4),
    }


# ============================================================
#  5. 自动边界识别
# ============================================================

def detect_boundary(prices: np.ndarray, click_idx: int,
                    min_prominence: float = 0.04) -> tuple:
    """
    自动边界识别：从用户点击的点出发，向左右扩展到最近的显著转折点。

    参数:
        prices: 原始收盘价序列
        click_idx: 用户点击的索引位置
        min_prominence: 最小 prominence 阈值（相对于序列标准差）

    返回: (start_idx, end_idx) 闭区间索引
    """
    s = np.asarray(prices, dtype=float)
    n = len(s)

    if n < 10 or click_idx < 0 or click_idx >= n:
        # 回退: 取点击位置左右各 15 根
        start = max(0, click_idx - 15)
        end = min(n - 1, click_idx + 15)
        return start, end

    normed = zscore_normalize(s)
    prominence_threshold = max(min_prominence, np.std(normed) * 0.3)

    peaks, _ = find_peaks(normed, prominence=prominence_threshold)
    valleys, _ = find_peaks(-normed, prominence=prominence_threshold)
    all_tps = sorted(set(peaks) | set(valleys))

    if len(all_tps) < 2:
        start = max(0, click_idx - 15)
        end = min(n - 1, click_idx + 15)
        return start, end

    # 向左找最近的转折点
    left_tps = [tp for tp in all_tps if tp < click_idx]
    start = left_tps[-1] if left_tps else max(0, click_idx - 15)

    # 向右找最近的转折点
    right_tps = [tp for tp in all_tps if tp > click_idx]
    end = right_tps[0] if right_tps else min(n - 1, click_idx + 15)

    # 如果边界太窄（< 5 根），向外扩展
    if end - start < 5:
        left_tps2 = [tp for tp in all_tps if tp < start]
        right_tps2 = [tp for tp in all_tps if tp > end]
        if left_tps2:
            start = left_tps2[-1]
        if right_tps2:
            end = right_tps2[0]
        if end - start < 5:
            start = max(0, click_idx - 10)
            end = min(n - 1, click_idx + 10)

    return int(start), int(end)


if __name__ == "__main__":
    # 简单自测: W底形态应得高分
    print("=== 纯形态匹配算法 自测 ===\n")

    # 生成一个经典W底
    def make_w_bottom(length):
        x = np.linspace(0, np.pi * 4, length)
        # W底: 两个谷 + 中间峰
        y = -np.sin(x) * 0.3  # 倒过来的正弦波
        y = y - y[0]  # 从0开始
        return y

    q = make_w_bottom(30)   # 30根K线的W底
    c1 = make_w_bottom(45)  # 45根K线的W底 — 形态相同，时间跨度不同
    c2 = np.cumsum(np.random.randn(45) * 0.02)  # 随机游走 — 不同形态

    r1 = compute_shape_score(q, c1)
    r2 = compute_shape_score(q, c2)

    print(f"查询段: 30根K线 W底")
    print(f"候选1: 45根K线 W底 (形态相同，跨度不同)")
    print(f"  综合得分: {r1['score']:.3f}")
    print(f"  轮廓: {r1['contour_score']:.3f}  骨架: {r1['skeleton_score']:.3f}  DTW: {r1['dtw_score']:.3f}")
    print(f"  尺度比: {r1['scale_ratio']}  尺度惩罚: {r1['scale_penalty']:.4f}")
    print()
    print(f"候选2: 45根K线 随机游走 (形态不同)")
    print(f"  综合得分: {r2['score']:.3f}")
    print(f"  轮廓: {r2['contour_score']:.3f}  骨架: {r2['skeleton_score']:.3f}  DTW: {r2['dtw_score']:.3f}")
    print()

    if r1["score"] > r2["score"]:
        print("✅ 自测通过: W底得分 > 随机游走得分")
    else:
        print("❌ 自测失败: 请检查算法")
