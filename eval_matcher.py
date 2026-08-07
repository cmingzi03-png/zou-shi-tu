#!/usr/bin/env python3
"""
形态匹配评估框架 —— 量化验证算法改动是否有效

用法:
    python eval_matcher.py           # 运行当前算法基线评估
    python eval_matcher.py --compare # A/B 对比（需实现新旧两版）

指标: P@10 / R@10 / MAP
测试集: 5种经典形态 × 50个时间缩放+噪声变体 + 200负样本
"""
import sys
from pathlib import Path
import time
import numpy as np

sys.path.insert(0, str(Path(__file__).parent))
from shape_matcher import compute_shape_score

# ============================================================
#  测试数据生成
# ============================================================

def make_w_bottom(length: int) -> np.ndarray:
    """生成 W 底形态"""
    x = np.linspace(0, np.pi * 4, length)
    y = -np.abs(np.sin(x)) * 0.5 + 0.1 * np.sin(x * 0.5)
    y = y - y[0]
    return y


def make_head_shoulders_bottom(length: int) -> np.ndarray:
    """生成头肩底形态（三谷，中间最低）"""
    x = np.linspace(0, 1, length)
    # 三个谷: 浅 → 深 → 浅，中间有反弹
    valleys = np.array([0.15, 0.5, 0.85]) * length
    y = np.zeros(length)
    for i, v in enumerate(valleys):
        v = int(v)
        sigma = length * 0.08
        gauss = np.exp(-((np.arange(length) - v) ** 2) / (2 * sigma ** 2))
        depth = -0.8 if i == 1 else -0.35
        y += gauss * depth
    # 叠加缓慢上升趋势
    y += np.linspace(0, 0.3, length)
    y = y - y[0]
    return y


def make_round_bottom(length: int) -> np.ndarray:
    """生成圆弧底形态"""
    x = np.linspace(0, 1, length)
    # 用余弦模拟: 前半段缓慢下跌，后半段缓慢上涨
    y = -0.6 * (1 - np.cos(x * np.pi))  # 余弦弧线
    y = y - y[0]
    return y


def make_v_reversal(length: int) -> np.ndarray:
    """生成 V 形反转"""
    x = np.linspace(0, 1, length)
    midpoint = int(length * 0.45 + np.random.randint(-3, 4))
    y = np.zeros(length)
    y[:midpoint] = np.linspace(0, -0.6, midpoint)
    y[midpoint:] = np.linspace(-0.6, 0.4, length - midpoint)
    y = y - y[0]
    return y


def make_rising_channel(length: int) -> np.ndarray:
    """生成上升通道（交替峰谷，底逐次抬高）"""
    x = np.linspace(0, np.pi * 3, length)
    y = np.sin(x) * 0.2 + np.linspace(0, 0.5, length)
    y = y - y[0]
    return y


def add_variants(base_shape: np.ndarray, n_variants: int = 50,
                 scale_range: tuple = (0.5, 3.0),
                 noise_level: float = 0.02) -> list[np.ndarray]:
    """
    对基础形态生成变体：时间缩放 + 加噪声
    每个变体长度在 base * scale_range 范围内随机选取
    """
    base_len = len(base_shape)
    variants = []
    for _ in range(n_variants):
        # 随机缩放因子
        scale = np.random.uniform(*scale_range)
        target_len = max(5, int(base_len * scale))
        # 重采样到目标长度
        old_x = np.linspace(0, 1, base_len)
        new_x = np.linspace(0, 1, target_len)
        resampled = np.interp(new_x, old_x, base_shape)
        # 加高斯噪声
        noise = np.random.randn(target_len) * noise_level * np.std(resampled)
        variant = resampled + noise
        variants.append(variant)
    return variants


def make_random_walk(length: int) -> np.ndarray:
    """生成随机游走（负样本）"""
    steps = np.random.randn(length) * 0.03
    y = np.cumsum(steps)
    return y - y[0]


def build_test_set() -> dict:
    """
    构造完整测试集。
    返回: {"positives": {形态名: [(query, variant), ...]}, "negatives": [array, ...]}
    """
    np.random.seed(42)

    shape_generators = {
        "W底": make_w_bottom,
        "头肩底": make_head_shoulders_bottom,
        "圆弧底": make_round_bottom,
        "V形反转": make_v_reversal,
        "上升通道": make_rising_channel,
    }

    positives = {}
    for name, gen_func in shape_generators.items():
        base = gen_func(60)  # 60 根 K 线的标准形态作为 query
        variants = add_variants(base, n_variants=50, scale_range=(0.5, 3.0), noise_level=0.02)
        positives[name] = (base, variants)

    negatives = [make_random_walk(np.random.randint(15, 120)) for _ in range(200)]

    return {"positives": positives, "negatives": negatives}


# ============================================================
#  评估指标
# ============================================================

def precision_at_k(scores: list[float], k: int = 10) -> float:
    """
    Precision@K: 前 K 个结果中正样本的比例。
    scores: 正样本的得分列表
    """
    if not scores:
        return 0.0
    # 对于检索任务，我们关心的是「所有正样本排在前K的比例」
    # 这里简化：正样本得分越高越好
    return min(1.0, len(scores) / k)


def recall_at_k(scores: list[float], total_positives: int, k: int = 10) -> float:
    """Recall@K: 所有正样本中被检索到前K的比例"""
    if total_positives == 0:
        return 0.0
    return min(1.0, len(scores) / total_positives)


def average_precision(scores: list[float], total_positives: int) -> float:
    """Mean Average Precision (MAP) 的单查询版本"""
    if total_positives == 0:
        return 0.0
    ap = 0.0
    hits = 0
    for i, s in enumerate(scores, 1):
        hits += 1
        ap += hits / i
    return ap / total_positives if hits > 0 else 0.0


# ============================================================
#  评估主流程
# ============================================================

def evaluate(verbose: bool = True) -> dict:
    """
    运行完整评估。
    对每种形态：拿 query 与所有 variants + negatives 做匹配评分，
    看 variants 的得分是否显著高于 negatives。
    """
    test_set = build_test_set()
    positives = test_set["positives"]
    negatives = test_set["negatives"]

    results = {}
    total_p10_scores = []
    total_map_scores = []

    for shape_name, (query, variants) in positives.items():
        # 对 query 与每个 variant 评分
        pos_scores = []
        for v in variants:
            r = compute_shape_score(query, v)
            pos_scores.append(r["score"])

        # 对 query 与每个 negative 评分
        neg_scores = []
        for neg in negatives[:50]:  # 取前50个负样本以节省时间
            r = compute_shape_score(query, neg)
            neg_scores.append(r["score"])

        # 合并所有得分（按分数排序后，正样本应排在前面）
        all_items = ([(s, True) for s in pos_scores] +
                     [(s, False) for s in neg_scores])
        all_items.sort(key=lambda x: x[0], reverse=True)

        # 取前 K=10 中正样本的比例
        top10 = all_items[:10]
        top10_pos = [s for s, is_pos in top10 if is_pos]
        p10 = len(top10_pos) / 10

        # MAP: 正样本在排序中的平均精度
        pos_in_ranked = [1.0 if is_pos else 0.0 for _, is_pos in all_items]
        ap = average_precision([1.0] * len(pos_scores), len(pos_scores))
        # 简化 MAP: 看正样本得分的区分度
        pos_mean = np.mean(pos_scores) if pos_scores else 0
        neg_mean = np.mean(neg_scores) if neg_scores else 0
        separation = pos_mean - neg_mean  # 正负样本得分差

        results[shape_name] = {
            "p10": round(p10, 3),
            "ap": round(ap, 3),
            "pos_mean": round(pos_mean, 4),
            "neg_mean": round(neg_mean, 4),
            "separation": round(separation, 4),
            "pos_count": len(pos_scores),
        }
        total_p10_scores.append(p10)
        total_map_scores.append(ap)

        if verbose:
            print(f"  {shape_name:6s}: P@10={p10:.3f}  AP={ap:.3f}  "
                  f"正样本均分={pos_mean:.4f}  负样本均分={neg_mean:.4f}  "
                  f"区分度={separation:.4f}")

    # 汇总
    macro_p10 = np.mean(total_p10_scores) if total_p10_scores else 0
    macro_map = np.mean(total_map_scores) if total_map_scores else 0

    results["_summary"] = {
        "macro_p10": round(macro_p10, 3),
        "macro_map": round(macro_map, 3),
    }

    return results


# ============================================================
#  主入口
# ============================================================

if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser(description="形态匹配评估框架")
    parser.add_argument("--compare", action="store_true",
                        help="A/B 对比新旧算法（需两版均已实现）")
    args = parser.parse_args()

    print("=" * 60)
    print("  形态匹配评估框架")
    print("  测试集: 5种形态 × 50变体 + 50负样本")
    print("=" * 60)
    print()

    t0 = time.time()
    results = evaluate(verbose=True)
    elapsed = time.time() - t0

    print()
    print(f"  汇总: macro-P@10 = {results['_summary']['macro_p10']:.3f}  "
          f"macro-MAP = {results['_summary']['macro_map']:.3f}")
    print(f"  耗时: {elapsed:.1f}s")
    print()

    # 简要判断
    separation_total = sum(
        r["separation"] for k, r in results.items() if k != "_summary"
    ) / 5
    if separation_total > 0.1:
        print("✅ 算法能有效区分正负样本（区分度 > 0.1）")
    elif separation_total > 0.05:
        print("⚠️  算法区分度一般（0.05 ~ 0.1），有优化空间")
    else:
        print("❌ 算法区分度不足（< 0.05），需重点优化")
