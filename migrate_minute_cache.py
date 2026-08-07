#!/usr/bin/env python3
"""
一次性迁移脚本：把旧的期货分钟周期文件内容并入 1min 缓存

旧文件名 *_5min.csv / *_30min.csv / *_60min.csv 里存的其实是 1 分钟数据
（akshare futures_zh_minute_sina 只有 1 分钟数据），所以直接按日期合并即可。
"""
import sys
from pathlib import Path
import pandas as pd

sys.path.insert(0, str(Path(__file__).parent))
from data_fetcher import FUTURE_DIR

print("=" * 60)
print("  期货分钟缓存迁移 — 旧周期文件 → 统一 1min 累积缓存")
print("=" * 60)
print()

stats = {"merged_files": 0, "total_rows": 0}

for f1min in sorted(FUTURE_DIR.glob("*_1min.csv")):
    code = f1min.stem.replace("_1min", "")
    frames = [f1min]
    suffixes = []
    for suffix in ("_5min", "_30min", "_60min"):
        f = FUTURE_DIR / f"{code}{suffix}.csv"
        if f.exists():
            frames.append(f)
            suffixes.append(suffix)
    if len(frames) == 1:
        continue  # 只有 1min 文件，无需合并

    dfs = [pd.read_csv(f) for f in frames]
    merged = pd.concat(dfs).drop_duplicates("date").sort_values("date")
    merged.to_csv(f1min, index=False)

    gain = len(merged) - len(dfs[0])
    print(f"  {code}: 合并 {len(frames)} 个文件 → {len(merged)} 根 "
          f"(净增 {gain:+d})  来源: {suffixes}")

    stats["merged_files"] += len(frames) - 1
    stats["total_rows"] += len(merged)

print()
print(f"总计: 额外合并 {stats['merged_files']} 个旧文件")
print()
print("下一步（需确认后执行）：")
print("  删除旧周期文件:")
for pattern in ("*_5min.csv", "*_30min.csv", "*_60min.csv"):
    for f in sorted(FUTURE_DIR.glob(pattern)):
        print(f"    rm '{f}'")
