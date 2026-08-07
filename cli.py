#!/usr/bin/env python3
"""
K线走势相似匹配 — CLI 原型工具

用法:
    # 第一步: 构建全市场索引（一次性，耗时较长）
    python cli.py build-index --pool-size 500

    # 第二步: 快速搜索相似走势（使用索引，秒级响应）
    python cli.py search-fast --code 600519 --start 2024-01-01 --end 2024-06-30

    # 小规模测试（不需要索引）
    python cli.py fetch --pool-size 50
    python cli.py search --code 600519 --start 2024-01-01 --end 2024-06-30

    # 交互模式
    python cli.py interactive
"""
import argparse
import os
import sys
import time
from pathlib import Path
from datetime import datetime

import pandas as pd
import numpy as np

# 添加项目根目录到 path
sys.path.insert(0, str(Path(__file__).parent))

from data_fetcher import (
    get_stock_list, get_future_list,
    fetch_stock_kline, fetch_future_kline,
    batch_fetch_stocks, ensure_dirs
)
from matcher import search_similar, segment_features


# ============================================================
#  子命令: fetch — 拉取候选池数据
# ============================================================

def cmd_fetch(args):
    """拉取候选池数据到本地缓存"""
    ensure_dirs()

    # 获取股票列表
    stock_list = get_stock_list()
    codes = stock_list["code"].tolist()
    names = dict(zip(stock_list["code"], stock_list["name"]))

    # 按成交量预筛选（取成交最活跃的 N 只）
    pool_size = min(args.pool_size, len(codes))
    top_codes = codes[:pool_size]

    print(f"\n准备拉取 {len(top_codes)} 只股票的 K 线数据")
    print(f"日期范围: {args.start_date} ~ {args.end_date or '今天'}")
    print(f"这可能需要较长时间（每只约 0.3 秒间隔）...\n")

    data = batch_fetch_stocks(
        top_codes,
        start_date=args.start_date,
        end_date=args.end_date,
        sleep_interval=0.3
    )

    # 保存候选池索引
    index = []
    for code in data:
        index.append({"code": code, "name": names.get(code, ""),
                       "rows": len(data[code])})

    index_df = pd.DataFrame(index)
    index_df.to_csv(Path(__file__).parent / "data" / "pool_index.csv", index=False)

    print(f"\n✓ 完成！已缓存 {len(data)} 只股票的数据")
    print(f"  索引已保存到 data/pool_index.csv")


# ============================================================
#  子命令: search — 搜索相似走势
# ============================================================

def cmd_search(args):
    """搜索与指定走势相似的股票"""
    ensure_dirs()

    # 1. 加载候选池索引
    index_path = Path(__file__).parent / "data" / "pool_index.csv"
    if not index_path.exists():
        print("错误: 尚未构建候选池，请先运行: python cli.py fetch")
        sys.exit(1)

    pool_index = pd.read_csv(index_path, dtype={"code": str})
    pool_codes = pool_index["code"].tolist()
    pool_names = dict(zip(pool_index["code"], pool_index["name"]))

    print(f"已加载候选池: {len(pool_codes)} 只股票")

    # 2. 获取查询股票数据
    print(f"\n获取查询标的: {args.code} ...")
    query_df = fetch_stock_kline(args.code, start_date="20150101")
    if query_df.empty:
        print(f"错误: 无法获取 {args.code} 的数据")
        sys.exit(1)

    # 3. 按日期范围截取查询段
    start_dt = pd.to_datetime(args.start)
    end_dt = pd.to_datetime(args.end)
    query_segment = query_df[(query_df["date"] >= start_dt) &
                              (query_df["date"] <= end_dt)]

    if len(query_segment) < 10:
        print(f"错误: 查询段的交易日不足（仅 {len(query_segment)} 天），至少需要 10 天")
        sys.exit(1)

    print(f"查询段: {args.start} ~ {args.end}，共 {len(query_segment)} 个交易日")
    qf = segment_features(query_segment)
    direction_map = {1: "上涨 📈", -1: "下跌 📉", 0: "震荡 ↔️"}
    print(f"趋势: {direction_map.get(qf['direction'], '未知')}  "
          f"收益率: {qf['total_return']:.2%}  "
          f"波动率: {qf['daily_vol']:.4f}  "
          f"转折点: {qf['turning_points']}")

    # 4. 加载候选池数据
    print(f"\n加载候选池数据...")
    candidate_pool = {}
    for i, code in enumerate(pool_codes):
        if code == args.code:
            continue  # 跳过自身
        df = fetch_stock_kline(code, start_date="20150101")
        if not df.empty and len(df) >= len(query_segment):
            candidate_pool[code] = df
        if (i + 1) % 200 == 0:
            print(f"  已加载: {i+1}/{len(pool_codes)}")

    print(f"有效候选: {len(candidate_pool)} 只")

    # 5. 搜索
    print(f"\n开始搜索相似走势（返回 Top {args.top}）...")
    start_time = time.time()
    results = search_similar(
        query_segment, candidate_pool,
        top_n=args.top, verbose=True
    )
    elapsed = time.time() - start_time

    # 6. 输出结果
    print(f"\n{'='*70}")
    print(f"  搜索完成！耗时 {elapsed:.1f} 秒")
    print(f"{'='*70}\n")

    for rank, r in enumerate(results, 1):
        code = r["code"]
        name = pool_names.get(code, "")
        score_pct = r["score"] * 100
        bar = "█" * max(1, int(score_pct / 5)) + "░" * (20 - max(1, int(score_pct / 5)))
        print(f"  #{rank:2d}  [{bar}] {score_pct:.1f}%")
        print(f"       {code} {name}")
        print(f"       匹配段: {r['start_date']} ~ {r['end_date']}")
        print(f"       DTW距离: {r['dtw_dist']:.4f}  皮尔逊相关: {r['pearson_corr']:.3f}")
        print()

    # 保存到 CSV
    out_path = Path(__file__).parent / "output" / \
               f"result_{args.code}_{args.start}_{args.end}.csv"
    out_path.parent.mkdir(exist_ok=True)
    pd.DataFrame(results).to_csv(out_path, index=False)
    print(f"结果已保存到: {out_path}")


# ============================================================
#  子命令: interactive — 交互模式
# ============================================================

def cmd_interactive(args):
    """交互式搜索"""
    ensure_dirs()

    # 加载候选池
    index_path = Path(__file__).parent / "data" / "pool_index.csv"
    if not index_path.exists():
        print("候选池尚未构建。请先运行: python cli.py fetch")
        print("或者现在构建:")
        size = input("  拉取前多少只股票? [默认 100]: ").strip()
        size = int(size) if size.isdigit() else 100

        # 模拟 args
        class FakeArgs:
            pool_size = size
            start_date = "20200101"
            end_date = None
        cmd_fetch(FakeArgs())

    pool_index = pd.read_csv(index_path, dtype={"code": str})
    pool_names = dict(zip(pool_index["code"], pool_index["name"]))
    print(f"候选池: {len(pool_index)} 只股票\n")

    while True:
        print("-" * 60)
        code = input("输入股票代码 (q 退出): ").strip()
        if code.lower() == 'q':
            break
        if not code:
            continue

        # 获取数据
        df = fetch_stock_kline(code, start_date="20150101")
        if df.empty:
            print(f"无法获取 {code} 的数据")
            continue

        # 显示可用日期范围
        print(f"  数据范围: {df['date'].min().strftime('%Y-%m-%d')} ~ "
              f"{df['date'].max().strftime('%Y-%m-%d')}")
        print(f"  共 {len(df)} 个交易日")

        start_str = input("起始日期 (YYYY-MM-DD): ").strip()
        end_str = input("结束日期 (YYYY-MM-DD): ").strip()

        try:
            start_dt = pd.to_datetime(start_str)
            end_dt = pd.to_datetime(end_str)
        except:
            print("日期格式错误")
            continue

        segment = df[(df["date"] >= start_dt) & (df["date"] <= end_dt)]
        if len(segment) < 10:
            print(f"交易日不足（仅 {len(segment)} 天）")
            continue

        print(f"  查询段: {len(segment)} 个交易日")
        qf = segment_features(segment)
        dmap = {1: "上涨📈", -1: "下跌📉", 0: "震荡↔️"}
        print(f"  趋势: {dmap.get(qf['direction'])}  收益率: {qf['total_return']:.2%}")

        top_n = input("返回结果数 [20]: ").strip()
        top_n = int(top_n) if top_n.isdigit() else 20

        # 加载候选池
        print("加载候选池数据...")
        pool = {}
        for i, c in enumerate(pool_index["code"]):
            if c == code:
                continue
            cdf = fetch_stock_kline(c, start_date="20150101")
            if not cdf.empty and len(cdf) >= len(segment):
                pool[c] = cdf

        print(f"搜索中（{len(pool)} 只候选）...")
        results = search_similar(segment, pool, top_n=top_n, verbose=True)

        print(f"\nTop {top_n} 结果:")
        print("-" * 60)
        for rank, r in enumerate(results, 1):
            name = pool_names.get(r["code"], "")
            print(f"  #{rank:2d}  {r['score']*100:5.1f}%  "
                  f"{r['code']} {name}  "
                  f"{r['start_date']}~{r['end_date']}")
        print()


# ============================================================
#  子命令: compare — 对比两只股票
# ============================================================

def cmd_compare(args):
    """对比两只股票的指定时间段走势"""
    df1 = fetch_stock_kline(args.code1, start_date="20150101")
    df2 = fetch_stock_kline(args.code2, start_date="20150101")

    if df1.empty or df2.empty:
        print("无法获取数据")
        return

    seg1 = df1[(df1["date"] >= args.start1) & (df1["date"] <= args.end1)]
    seg2 = df2[(df2["date"] >= args.start2) & (df2["date"] <= args.end2)]

    if len(seg1) < 5 or len(seg2) < 5:
        print("数据不足")
        return

    from matcher import (zscore_normalize, compute_dtw_distance,
                          compute_pearson_correlation, compute_similarity_score,
                          segment_features)

    c1 = zscore_normalize(seg1["close"].values)
    c2 = zscore_normalize(seg2["close"].values)

    dtw = compute_dtw_distance(c1, c2)
    corr = compute_pearson_correlation(c1, c2)
    feat1 = segment_features(seg1)
    feat2 = segment_features(seg2)
    score = compute_similarity_score(dtw, corr, feat1, feat2)

    print(f"\n相似度: {score*100:.1f}%")
    print(f"DTW距离: {dtw:.4f}")
    print(f"皮尔逊相关: {corr:.3f}")
    print(f"序列1长度: {len(seg1)} 天")
    print(f"序列2长度: {len(seg2)} 天")


# ============================================================
#  子命令: search-fast — 使用索引的快速搜索
# ============================================================

def cmd_search_fast(args):
    """使用预计算索引进行快速搜索"""
    from search_engine import search, index_stats

    # 检查索引
    stats = index_stats()
    if stats["status"] != "ready":
        print("错误: 索引未构建，请先运行: python cli.py build-index")
        sys.exit(1)

    print(f"索引状态: {stats['stock_count']} 只股票, "
          f"{stats['segment_count']} 个片段, "
          f"{stats['db_size_mb']:.1f} MB")

    # 获取查询股票数据
    stock_list = pd.read_csv(
        Path(__file__).parent / "data" / "stock_list.csv", dtype={"code": str}
    )
    stock_names = dict(zip(stock_list["code"], stock_list["name"]))

    print(f"\n获取查询标的: {args.code} ...")
    query_df = fetch_stock_kline(args.code, start_date="20150101")
    if query_df.empty:
        print(f"错误: 无法获取 {args.code} 的数据")
        sys.exit(1)

    # 按日期截取
    start_dt = pd.to_datetime(args.start)
    end_dt = pd.to_datetime(args.end)
    query_segment = query_df[(query_df["date"] >= start_dt) &
                              (query_df["date"] <= end_dt)]

    if len(query_segment) < 10:
        print(f"错误: 查询段仅 {len(query_segment)} 天，至少需要 10 天")
        sys.exit(1)

    query_name = stock_names.get(args.code, args.code)
    print(f"查询: {args.code} {query_name}  "
          f"{args.start} ~ {args.end} 共 {len(query_segment)} 天")

    # 搜索
    results = search(query_segment, top_n=args.top, max_coarse=args.coarse)

    # 输出
    print(f"\n{'='*70}")
    print(f"  Top {len(results)} 相似走势")
    print(f"{'='*70}\n")

    for rank, r in enumerate(results, 1):
        code = r["code"]
        name = stock_names.get(code, "")
        score_pct = r["score"] * 100
        bar = "█" * max(1, int(score_pct / 5)) + "░" * (20 - max(1, int(score_pct / 5)))
        print(f"  #{rank:2d}  [{bar}] {score_pct:.1f}%")
        print(f"       {code} {name}")
        print(f"       匹配段: {r['start_date']} ~ {r['end_date']}")
        print(f"       DTW距离: {r['dtw_dist']:.4f}  皮尔逊: {r['pearson_corr']:.3f}")
        print()

    # 保存
    out_path = Path(__file__).parent / "output" / \
               f"result_{args.code}_{args.start}_{args.end}.csv"
    out_path.parent.mkdir(exist_ok=True)
    pd.DataFrame(results).to_csv(out_path, index=False)
    print(f"结果已保存: {out_path}")


# ============================================================
#  子命令: stats — 索引统计
# ============================================================

def cmd_stats(args):
    """查看索引统计"""
    from search_engine import index_stats

    stats = index_stats()
    if stats["status"] != "ready":
        print("索引未构建。运行: python cli.py build-index")
        return

    print(f"\n索引统计")
    print(f"{'='*40}")
    print(f"  股票数量:   {stats['stock_count']}")
    print(f"  总片段数:   {stats['segment_count']}")
    print(f"  数据库大小: {stats['db_size_mb']:.1f} MB")
    print(f"\n  窗口分布:")
    for ws, cnt, avg_vol, avg_tp in stats["window_stats"]:
        print(f"    {ws:4d}天  {cnt:6d} 片段  "
              f"avg_vol={avg_vol:.4f}  avg_tp={avg_tp:.1f}")
    print(f"\n  趋势分布:")
    dmap = {-1: "下跌", 0: "震荡", 1: "上涨"}
    for d, cnt in stats["direction_stats"]:
        print(f"    {dmap.get(d, '?')}: {cnt}")
    print()


# ============================================================
#  主入口
# ============================================================

def main():
    parser = argparse.ArgumentParser(
        description="K线走势相似匹配 — 原型工具",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    subparsers = parser.add_subparsers(dest="command", help="子命令")

    # build-index: 构建全市场特征索引
    p_build = subparsers.add_parser("build-index", help="构建全市场特征索引")
    p_build.add_argument("--pool-size", type=int, default=None,
                         help="索引股票数量（默认全部 ~5000）")
    p_build.add_argument("--workers", type=int, default=4,
                         help="并行下载线程数（默认 4）")
    p_build.add_argument("--start-date", default="20150101",
                         help="数据起始日期")
    p_build.add_argument("--force", action="store_true",
                         help="重新索引已构建过的股票（数据更新后使用）")

    # search-fast: 使用索引的快速搜索
    p_fast = subparsers.add_parser("search-fast", help="快速搜索（需先构建索引）")
    p_fast.add_argument("--code", required=True, help="股票代码")
    p_fast.add_argument("--start", required=True, help="起始日期 YYYY-MM-DD")
    p_fast.add_argument("--end", required=True, help="结束日期 YYYY-MM-DD")
    p_fast.add_argument("--top", type=int, default=20, help="返回结果数")
    p_fast.add_argument("--coarse", type=int, default=300,
                         help="粗筛候选数上限")

    # fetch: 小规模拉取
    p_fetch = subparsers.add_parser("fetch", help="拉取候选池数据（小规模）")
    p_fetch.add_argument("--pool-size", type=int, default=100,
                         help="候选池股票数量（默认 100）")
    p_fetch.add_argument("--start-date", default="20200101",
                         help="数据起始日期")
    p_fetch.add_argument("--end-date", default=None,
                         help="数据结束日期（默认今天）")

    # search: 小规模搜索（不使用索引）
    p_search = subparsers.add_parser("search", help="搜索相似走势（小规模，不使用索引）")
    p_search.add_argument("--code", required=True, help="股票代码")
    p_search.add_argument("--start", required=True, help="起始日期 YYYY-MM-DD")
    p_search.add_argument("--end", required=True, help="结束日期 YYYY-MM-DD")
    p_search.add_argument("--top", type=int, default=20, help="返回结果数")

    # stats: 索引统计
    subparsers.add_parser("stats", help="查看索引统计信息")

    # interactive: 交互模式
    subparsers.add_parser("interactive", help="交互模式")

    # compare: 对比模式
    p_comp = subparsers.add_parser("compare", help="直接对比两只股票")
    p_comp.add_argument("--code1", required=True)
    p_comp.add_argument("--start1", required=True)
    p_comp.add_argument("--end1", required=True)
    p_comp.add_argument("--code2", required=True)
    p_comp.add_argument("--start2", required=True)
    p_comp.add_argument("--end2", required=True)

    args = parser.parse_args()

    if args.command == "build-index":
        from build_index import build_full_index
        build_full_index(
            pool_size=args.pool_size,
            workers=args.workers,
            start_date=args.start_date,
            force=args.force
        )
    elif args.command == "search-fast":
        cmd_search_fast(args)
    elif args.command == "stats":
        cmd_stats(args)
    elif args.command == "fetch":
        cmd_fetch(args)
    elif args.command == "search":
        cmd_search(args)
    elif args.command == "interactive":
        cmd_interactive(args)
    elif args.command == "compare":
        cmd_compare(args)
    else:
        parser.print_help()


if __name__ == "__main__":
    main()
