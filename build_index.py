#!/usr/bin/env python3
"""
构建全市场特征索引

1. 批量拉取 A 股日 K 线数据到本地 CSV
2. 对每只股票按滑动窗口预计算特征向量
3. 存入 SQLite 数据库，供搜索时粗筛使用
"""
import sqlite3
import time
import sys
from pathlib import Path
from datetime import datetime
from concurrent.futures import ThreadPoolExecutor, as_completed

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).parent))
from data_fetcher import (
    get_stock_list, fetch_stock_kline,
    STOCK_DIR, DATA_DIR, ensure_dirs
)
from matcher import segment_features

DB_PATH = DATA_DIR / "market_index.db"

# 预计算的窗口大小（交易日）
WINDOW_SIZES = [20, 40, 60, 120]
# 滑动步长（每 N 个交易日取一个窗口）
WINDOW_STEP = 10


def init_db():
    """初始化 SQLite 数据库"""
    conn = sqlite3.connect(str(DB_PATH))
    cur = conn.cursor()

    # 股票元信息
    cur.execute("""
        CREATE TABLE IF NOT EXISTS stocks (
            code TEXT PRIMARY KEY,
            name TEXT,
            data_start TEXT,
            data_end TEXT,
            row_count INTEGER,
            updated_at TEXT
        )
    """)

    # 预计算的特征片段索引
    cur.execute("""
        CREATE TABLE IF NOT EXISTS segments (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            code TEXT NOT NULL,
            window_size INTEGER NOT NULL,
            start_date TEXT NOT NULL,
            end_date TEXT NOT NULL,
            start_idx INTEGER NOT NULL,
            end_idx INTEGER NOT NULL,
            direction INTEGER NOT NULL,
            total_return REAL,
            up_ratio REAL,
            daily_vol REAL,
            price_range REAL,
            avg_body_ratio REAL,
            avg_upper_shadow REAL,
            avg_lower_shadow REAL,
            turning_points INTEGER,
            FOREIGN KEY (code) REFERENCES stocks(code)
        )
    """)

    # 索引加速查询
    cur.execute("""
        CREATE INDEX IF NOT EXISTS idx_segments_code
        ON segments(code)
    """)
    cur.execute("""
        CREATE INDEX IF NOT EXISTS idx_segments_window_dir
        ON segments(window_size, direction)
    """)
    cur.execute("""
        CREATE INDEX IF NOT EXISTS idx_segments_vol
        ON segments(daily_vol)
    """)

    conn.commit()
    return conn


def compute_segments(code: str, df: pd.DataFrame,
                     window_sizes: list = None) -> list[dict]:
    """
    对一只股票的历史数据，按多个窗口大小预计算特征片段

    返回: [{code, window_size, start_date, end_date, ...features}, ...]
    """
    if window_sizes is None:
        window_sizes = WINDOW_SIZES

    n = len(df)
    segments = []

    for ws in window_sizes:
        if n < ws:
            continue
        # 按步长滑动
        for i in range(0, n - ws + 1, WINDOW_STEP):
            seg = df.iloc[i:i + ws]
            try:
                feats = segment_features(seg)
                segments.append({
                    "code": code,
                    "window_size": ws,
                    "start_date": str(seg.iloc[0]["date"])[:10],
                    "end_date": str(seg.iloc[-1]["date"])[:10],
                    "start_idx": i,
                    "end_idx": i + ws - 1,
                    **feats,
                })
            except Exception:
                continue

    return segments


def build_stock_index(code: str, name: str, db_path: str, start_date="20150101",
                      force: bool = False):
    """
    拉取单只股票数据并为其构建索引
    每个线程使用独立的 SQLite 连接
    force=True 时删除旧片段重新索引（用于数据更新后刷新）
    """
    conn = sqlite3.connect(db_path)
    cur = conn.cursor()

    # 检查是否已有索引
    cur.execute("SELECT updated_at FROM stocks WHERE code = ?", (code,))
    row = cur.fetchone()
    if row and not force:
        # 已索引过，跳过
        return {"code": code, "status": "skipped"}
    if row:
        cur.execute("DELETE FROM segments WHERE code = ?", (code,))

    # 拉取数据
    df = fetch_stock_kline(code, start_date=start_date)
    if df.empty or len(df) < 20:
        return {"code": code, "status": "no_data"}

    # 写入 stock 元信息
    cur.execute("""
        INSERT OR REPLACE INTO stocks (code, name, data_start, data_end, row_count, updated_at)
        VALUES (?, ?, ?, ?, ?, ?)
    """, (
        code, name,
        str(df["date"].min())[:10],
        str(df["date"].max())[:10],
        len(df),
        datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    ))

    # 计算特征片段
    segments = compute_segments(code, df)
    if segments:
        # 批量插入
        rows = [
            (s["code"], s["window_size"], s["start_date"], s["end_date"],
             s["start_idx"], s["end_idx"], s["direction"], s["total_return"],
             s["up_ratio"], s["daily_vol"], s["price_range"],
             s["avg_body_ratio"], s["avg_upper_shadow"], s["avg_lower_shadow"],
             s["turning_points"])
            for s in segments
        ]
        cur.executemany("""
            INSERT INTO segments
            (code, window_size, start_date, end_date, start_idx, end_idx,
             direction, total_return, up_ratio, daily_vol, price_range,
             avg_body_ratio, avg_upper_shadow, avg_lower_shadow, turning_points)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """, rows)

    conn.commit()
    conn.close()
    return {"code": code, "status": "ok", "segments": len(segments)}


def build_full_index(pool_size: int = None, workers: int = 4,
                     start_date: str = "20150101", force: bool = False):
    """
    构建全市场索引

    参数:
        pool_size: 索引的股票数量（None = 全部）
        workers: 并行下载线程数
        start_date: 数据起始日期
        force: True 时重新索引已构建过的股票（数据更新后用）
    """
    ensure_dirs()
    conn = init_db()

    stock_list = get_stock_list()
    all_codes = stock_list["code"].tolist()
    all_names = dict(zip(stock_list["code"], stock_list["name"]))

    if pool_size:
        all_codes = all_codes[:pool_size]
        all_names = {c: all_names[c] for c in all_codes}

    total = len(all_codes)
    print(f"开始构建索引: {total} 只股票, {workers} 线程")
    print(f"数据起始日期: {start_date}")
    print(f"窗口大小: {WINDOW_SIZES}, 步长: {WINDOW_STEP}")
    print()

    ok, skipped, failed = 0, 0, 0
    start_time = time.time()

    # 分批并行处理
    batch_size = 20
    for batch_start in range(0, total, batch_size):
        batch_end = min(batch_start + batch_size, total)
        batch_codes = all_codes[batch_start:batch_end]

        with ThreadPoolExecutor(max_workers=workers) as executor:
            futures = {
                executor.submit(
                    build_stock_index, code, all_names.get(code, ""),
                    str(DB_PATH), start_date, force
                ): code
                for code in batch_codes
            }
            for future in as_completed(futures):
                result = future.result()
                if result["status"] == "ok":
                    ok += 1
                elif result["status"] == "skipped":
                    skipped += 1
                else:
                    failed += 1

        # 进度报告
        done = batch_end
        elapsed = time.time() - start_time
        rate = done / max(elapsed, 1)
        eta = (total - done) / max(rate, 0.01)
        print(f"  进度: {done}/{total} "
              f"(OK:{ok} Skip:{skipped} Fail:{failed}) "
              f"速率:{rate:.1f}/s ETA:{eta:.0f}s")

        # 小延迟避免被限流
        time.sleep(0.5)

    conn.close()

    elapsed = time.time() - start_time
    print(f"\n{'='*50}")
    print(f"索引构建完成!")
    print(f"  成功: {ok}, 跳过: {skipped}, 失败: {failed}")
    print(f"  耗时: {elapsed:.0f}s ({elapsed/60:.1f}分钟)")

    # 统计信息
    conn = sqlite3.connect(str(DB_PATH))
    cur = conn.cursor()
    cur.execute("SELECT COUNT(*) FROM segments")
    seg_count = cur.fetchone()[0]
    cur.execute("SELECT COUNT(*) FROM stocks")
    stock_count = cur.fetchone()[0]
    cur.execute("""
        SELECT window_size, COUNT(*) FROM segments
        GROUP BY window_size ORDER BY window_size
    """)
    ws_stats = cur.fetchall()
    conn.close()

    print(f"  索引股票: {stock_count} 只")
    print(f"  预计算片段: {seg_count} 个")
    for ws, cnt in ws_stats:
        print(f"    窗口 {ws}天: {cnt} 片段")
    print(f"  数据库: {DB_PATH} ({DB_PATH.stat().st_size / 1024 / 1024:.1f} MB)")


if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser(description="构建全市场特征索引")
    parser.add_argument("--pool-size", type=int, default=None,
                        help="索引股票数量（默认全部）")
    parser.add_argument("--workers", type=int, default=4,
                        help="并行线程数")
    parser.add_argument("--start-date", default="20150101",
                        help="数据起始日期")
    parser.add_argument("--force", action="store_true",
                        help="重新索引已构建过的股票（数据更新后使用）")
    args = parser.parse_args()

    build_full_index(
        pool_size=args.pool_size,
        workers=args.workers,
        start_date=args.start_date,
        force=args.force
    )
