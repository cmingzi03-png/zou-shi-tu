#!/usr/bin/env python3
"""
定时累积期货 1 分钟缓存 — 建议交易时段每小时运行一次

每次运行:
  - 拉取 83 个期货品种的最新 1 分钟 K 线
  - 与本地缓存合并去重（数据随时间持续累积）
  - 交易时段之外运行无害（接口返回空或旧数据被缓存逻辑跳过）
"""
import sys, time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from data_fetcher import _fetch_future_1min, FUTURE_DIR, ensure_dirs

ensure_dirs()

# 从日线文件中提取期货代码列表（日线数据已覆盖全部品种）
codes = sorted({f.stem.replace("_daily", "")
                for f in FUTURE_DIR.glob("*_daily.csv")})

print(f"{'='*50}")
print(f"  期货 1min 缓存定时累积 — {len(codes)} 个品种")
print(f"  {time.strftime('%Y-%m-%d %H:%M:%S')}")
print(f"{'='*50}")

ok = fail = 0
for i, code in enumerate(codes):
    try:
        df = _fetch_future_1min(code, force_refresh=True)
        if df.empty:
            fail += 1
        else:
            ok += 1
    except Exception:
        fail += 1

    # 每 10 个报告一次进度
    if (i + 1) % 10 == 0:
        print(f"  进度: {i+1}/{len(codes)}  (OK:{ok} FAIL:{fail})")

    time.sleep(0.5)

print(f"\n完成: 成功 {ok}, 失败 {fail}")
