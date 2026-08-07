#!/usr/bin/env python3
"""
K线相似匹配 — Web 应用 (FastAPI + 内嵌前端)
启动: python server.py
访问: http://localhost:8765
"""
import sys
import json
from pathlib import Path
from datetime import datetime

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).parent))

from fastapi import FastAPI, Query, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
import uvicorn

from data_fetcher import fetch_stock_kline, get_stock_list, DATA_DIR
from search_engine import search_current, init_candidate_pool
from data_cache import load_cache, get_price_series
from matcher import segment_features, zscore_normalize
from shape_matcher import detect_boundary
import alert_engine

app = FastAPI(title="K线相似匹配", version="0.1.0")

# 服务静态文件
out_dir = Path(__file__).parent / "output"
out_dir.mkdir(exist_ok=True)

# 保存的走势片段
SAVED_SEGMENTS_FILE = Path(__file__).parent / "data" / "saved_segments.json"

def load_saved_segments() -> list[dict]:
    if SAVED_SEGMENTS_FILE.exists():
        import json
        with open(SAVED_SEGMENTS_FILE) as f:
            return json.load(f)
    return []

def save_saved_segments(segments: list[dict]):
    import json
    SAVED_SEGMENTS_FILE.parent.mkdir(exist_ok=True)
    with open(SAVED_SEGMENTS_FILE, "w") as f:
        json.dump(segments, f, ensure_ascii=False, indent=2)


# 自选列表
WATCHLIST_FILE = Path(__file__).parent / "data" / "watchlist.json"

def load_watchlist() -> list[dict]:
    if WATCHLIST_FILE.exists():
        import json
        with open(WATCHLIST_FILE) as f:
            return json.load(f)
    return []

def save_watchlist(items: list[dict]):
    import json
    WATCHLIST_FILE.parent.mkdir(exist_ok=True)
    with open(WATCHLIST_FILE, "w") as f:
        json.dump(items, f, ensure_ascii=False, indent=2)


# ---- 名称映射缓存（避免每个请求重复读 CSV） ----

_name_maps_cache: tuple[dict, dict] | None = None

def get_name_maps() -> tuple[dict, dict]:
    """加载 (股票名称映射, 期货名称映射)，带内存缓存"""
    global _name_maps_cache
    if _name_maps_cache is not None:
        return _name_maps_cache
    try:
        sl = pd.read_csv(DATA_DIR / "stock_list.csv", dtype={"code": str})
        stock_names = dict(zip(sl["code"], sl["name"]))
    except Exception:
        stock_names = {}
    try:
        fl = pd.read_csv(DATA_DIR / "future_list.csv", dtype={"code": str})
        future_names = dict(zip(fl["code"], fl["name"]))
    except Exception:
        future_names = {}
    _name_maps_cache = (stock_names, future_names)
    return _name_maps_cache


# ============================================================
#  API 接口
# ============================================================

@app.get("/api/stocks")
async def api_stocks(q: str = Query("", description="搜索关键词")):
    """股票+期货搜索/自动补全"""
    # 合并 A股 + 期货列表
    frames = []
    try:
        stocks = get_stock_list()
        stocks["market"] = "stock"
        frames.append(stocks)
    except Exception:
        pass
    try:
        fl_path = DATA_DIR / "future_list.csv"
        if fl_path.exists():
            futures = pd.read_csv(fl_path, dtype={"code": str})
            futures["market"] = "future"
            frames.append(futures)
    except Exception:
        pass

    if not frames:
        return JSONResponse([])

    df = pd.concat(frames, ignore_index=True)

    if q:
        terms = q.split()
        mask = pd.Series(False, index=df.index)
        for term in terms:
            mask |= df["code"].str.contains(term, na=False)
            mask |= df["name"].str.contains(term, na=False)
        df = df[mask]

    results = []
    for _, row in df.head(50).iterrows():
        results.append({
            "code": str(row["code"]),
            "name": str(row["name"]),
            "market": str(row.get("market", "stock")),
        })
    return JSONResponse(results)


@app.get("/api/kline")
def api_kline(code: str = Query(...), market: str = Query("stock"),
              period: str = Query("daily", description="1min|5min|30min|60min|daily|weekly|monthly")):
    """获取某只股票或期货的K线数据（支持多周期）"""
    stock_names, future_names = get_name_maps()
    if market == "future":
        from data_fetcher import fetch_future_kline
        # 分钟级数据强制刷新，确保图表总是显示最新 K 线
        force = period in ("1min", "5min", "30min", "60min")
        df = fetch_future_kline(code, start_date="20150101", period=period, force_refresh=force)
        name = future_names.get(code, code)
    else:
        df = fetch_stock_kline(code, start_date="20150101", period=period)
        name = stock_names.get(code, code)

    if df.empty:
        raise HTTPException(404, f"无法获取 {code} 的数据")

    data = []
    is_intraday = period in ("1min", "5min", "30min", "60min")
    for _, row in df.iterrows():
        dt = row["date"]
        if is_intraday:
            # lightweight-charts 要求分钟数据使用 Unix 时间戳（秒）
            time_val = int(dt.timestamp()) if hasattr(dt, 'timestamp') else dt.value // 1_000_000_000
        else:
            time_val = str(dt)[:10]  # "2026-05-28"
        data.append({
            "time": time_val,
            "open": float(row["open"]),
            "high": float(row["high"]),
            "low": float(row["low"]),
            "close": float(row["close"]),
            "volume": float(row.get("volume", 0)),
        })
    return JSONResponse({
        "code": code,
        "name": name,
        "market": market,
        "start": data[0]["time"],
        "end": data[-1]["time"],
        "count": len(data),
        "data": data,
    })


@app.get("/api/search")
def api_search(
    code: str = Query(...),
    start: str = Query(...),
    end: str = Query(...),
    top: int = Query(30, ge=5, le=100),
    market: str = Query("all", description="stock | future | all"),
    period: str = Query("daily", description="1min|5min|30min|60min|daily|weekly|monthly"),
    mode: str = Query("price", description="price | macd | shape"),
):
    """搜索当前走势与查询段最相似的标的"""
    is_intraday = period in ("1min", "5min", "30min", "60min")

    # 获取查询段数据（自动判断股票/期货）
    stock_names, future_names = get_name_maps()
    if code in future_names:
        from data_fetcher import fetch_future_kline
        # 分钟级查询标的强制刷新，确保选段基于最新数据
        force = is_intraday
        query_df = fetch_future_kline(code, start_date="20150101", period=period, force_refresh=force)
    else:
        query_df = fetch_stock_kline(code, start_date="20150101", period=period)
    if query_df.empty:
        raise HTTPException(404, f"无法获取 {code} 的数据")

    if is_intraday:
        # 分钟数据用 Unix 时间戳定位起止
        try:
            start_ts = int(start)
            end_ts = int(end)
        except ValueError:
            start_dt = pd.to_datetime(start)
            end_dt = pd.to_datetime(end)
            query_segment = query_df[(query_df["date"] >= start_dt) &
                                      (query_df["date"] <= end_dt)]
        else:
            query_segment = query_df[(query_df["date"].astype('int64') // 1_000_000_000 >= start_ts) &
                                      (query_df["date"].astype('int64') // 1_000_000_000 <= end_ts)]
    else:
        start_dt = pd.to_datetime(start)
        end_dt = pd.to_datetime(end)
        query_segment = query_df[(query_df["date"] >= start_dt) &
                                  (query_df["date"] <= end_dt)]

    min_bars = 10 if not is_intraday else 20
    if len(query_segment) < min_bars:
        raise HTTPException(400, f"查询段至少需要{min_bars}根K线，当前仅 {len(query_segment)} 根")

    # 提取特征
    qf = segment_features(query_segment)
    q_norm = zscore_normalize(query_segment["close"].values.astype(float))
    q_dates = [str(d)[:19] if is_intraday else str(d)[:10] for d in query_segment["date"]]

    # 搜索（market=all 时 A股/期货分开搜索，各自独立取 Top N）
    import search_engine as se

    def _run(mk: str) -> list[dict]:
        if mode == "macd":
            return se.search_macd(query_segment, top_n=top, market=mk,
                                   query_code=code, period=period, verbose=False)
        elif mode == "shape":
            # search_shape_current 是生成器，需物化为列表（取最后一批即完整结果）
            batches = list(se.search_shape_current(query_segment, top_n=top, market=mk, verbose=False))
            return (batches[-1] if batches else [])[:top]
        elif is_intraday:
            return se.search_intraday(query_segment, top_n=top, period=period, market=mk,
                                       query_code=code, verbose=False)
        else:
            return search_current(query_segment, top_n=top, market=mk, verbose=False)

    grouped = (market == "all")
    if grouped:
        stock_results = _run("stock")
        future_results = _run("future")
        results = sorted(stock_results + future_results,
                         key=lambda r: r["score"], reverse=True)[:top]
    else:
        stock_results = future_results = None
        results = _run(market)

    # 填充名称（名称映射已在上方加载）
    all_results = results + (stock_results or []) + (future_results or [])
    for r in all_results:
        if r["type"] == "stock":
            r["name"] = stock_names.get(r["code"], r["code"])
        else:
            r["name"] = future_names.get(r["code"], r.get("name", r["code"]))

    dmap = {1: "上涨📈", -1: "下跌📉", 0: "震荡↔️"}
    return JSONResponse({
        "query": {
            "code": code,
            "name": stock_names.get(code, code),
            "start": start,
            "end": end,
            "count": len(query_segment),
            "direction": dmap.get(qf["direction"], "?"),
            "total_return": round(qf["total_return"] * 100, 2),
            "volatility": round(qf["daily_vol"], 4),
        },
        "results": results,
        "grouped": grouped,
        "stock_results": stock_results,
        "future_results": future_results,
        "query_norm": q_norm.tolist(),
        "query_dates": q_dates,
        "total_candidates": len(init_candidate_pool()),
        "elapsed": round(se._last_elapsed, 1),
        "period": period,
    })


@app.get("/api/compare")
def api_compare(
    code: str = Query(...),
    start: str = Query(...),
    end: str = Query(...),
    market: str = Query("stock"),
    period: str = Query("daily"),
):
    """获取某标的指定段的K线数据（用于对比图）"""
    # 自动判断股票/期货
    _, future_names = get_name_maps()
    if market == "future" or code in future_names:
        from data_fetcher import fetch_future_kline
        df = fetch_future_kline(code, start_date="20150101", period=period)
    else:
        df = fetch_stock_kline(code, start_date="20150101", period=period)

    if df.empty:
        raise HTTPException(404)

    is_intraday = period in ("1min", "5min", "30min", "60min")
    if is_intraday:
        # 支持两种格式: Unix 秒时间戳 或 ISO datetime 字符串
        try:
            s = int(start)
            e = int(end)
            s = pd.to_datetime(s, unit='s')
            e = pd.to_datetime(e, unit='s')
        except (ValueError, TypeError):
            s = pd.to_datetime(start)
            e = pd.to_datetime(end)
        seg = df[(df["date"] >= s) & (df["date"] <= e)]
    else:
        seg = df[(df["date"] >= start) & (df["date"] <= end)]

    if len(seg) < 5:
        raise HTTPException(400, "数据不足")

    norm = zscore_normalize(seg["close"].values.astype(float))
    candles = []
    for _, row in seg.iterrows():
        dt = row["date"]
        if is_intraday:
            time_val = int(dt.timestamp()) if hasattr(dt, 'timestamp') else dt.value // 1_000_000_000
        else:
            time_val = str(dt)[:10]
        candles.append({
            "time": time_val,
            "open": float(row["open"]),
            "high": float(row["high"]),
            "low": float(row["low"]),
            "close": float(row["close"]),
        })

    dates_out = [str(d)[:19] if is_intraday else str(d)[:10] for d in seg["date"]]
    return JSONResponse({
        "code": code,
        "dates": dates_out,
        "norm": norm.tolist(),
        "close": seg["close"].values.astype(float).tolist(),
        "candles": candles,
    })


# ---- 纯形态匹配 - SSE 流式回测 & 自动边界 ----

@app.get("/api/search-shape-stream")
async def api_search_shape_stream(
    code: str = Query(...),
    start: str = Query(...),
    end: str = Query(...),
    market: str = Query("all"),
    period: str = Query("daily"),
    sub_mode: str = Query("history", description="current | history"),
    request: Request = None,
):
    """
    SSE 流式返回形态匹配结果（统一入口）。
    sub_mode=current: 当前选股（匹配每只标的最新走势）
    sub_mode=history: 历史回测（滑动窗口 + 后续走势）
    """
    import search_engine as se
    import json as _json
    import anyio

    stock_names, future_names = get_name_maps()
    is_intraday = period in ("1min", "5min", "30min", "60min")

    # 获取查询段数据
    if code in future_names:
        from data_fetcher import fetch_future_kline
        query_df = fetch_future_kline(code, start_date="20150101", period=period,
                                       force_refresh=is_intraday)
    else:
        query_df = fetch_stock_kline(code, start_date="20150101", period=period)
    if query_df.empty:
        raise HTTPException(404, f"无法获取 {code} 的数据")

    # 截取查询段
    if is_intraday:
        try:
            s_ts, e_ts = int(start), int(end)
        except (ValueError, TypeError):
            s_dt, e_dt = pd.to_datetime(start), pd.to_datetime(end)
            query_segment = query_df[(query_df["date"] >= s_dt) &
                                      (query_df["date"] <= e_dt)]
        else:
            ts = query_df["date"].astype('int64') // 1_000_000_000
            query_segment = query_df[(ts >= s_ts) & (ts <= e_ts)]
    else:
        s_dt = pd.to_datetime(start)
        e_dt = pd.to_datetime(end)
        query_segment = query_df[(query_df["date"] >= s_dt) &
                                  (query_df["date"] <= e_dt)]

    min_bars = 10 if not is_intraday else 20
    if len(query_segment) < min_bars:
        raise HTTPException(400, f"查询段至少需要{min_bars}根K线")

    async def event_stream():
        """异步生成器：在 threadpool 中逐批获取结果，批次间检查客户端断连"""
        import time as _t
        _t0 = _t.time()
        try:
            _t1 = _t.time()
            gen = (se.search_shape_current(query_segment, market=market,
                                           batch_size=15, verbose=False)
                   if sub_mode == "current"
                   else se.search_shape_history(query_segment, market=market,
                                                 max_candidates=60, batch_size=10, verbose=False))
            print(f"[SSE] generator created in {(_t.time()-_t1)*1000:.0f}ms", flush=True)
            yield f"data: {_json.dumps({'start': True, 'elapsed': 0})}\n\n"
            print(f"[SSE] start sent at {(_t.time()-_t0)*1000:.0f}ms", flush=True)
            processed = 0
            _sentinel = object()
            while True:
                # 在 threadpool 中取下一批，释放 async 事件循环
                # 使用 next(gen, sentinel) 避免 StopIteration 跨线程传播被 RuntimeError 包装
                batch = await anyio.to_thread.run_sync(next, gen, _sentinel)
                if batch is _sentinel:
                    break
                # ★ 客户端断连则停止迭代，释放线程资源
                if request and await request.is_disconnected():
                    gen.close()
                    print(f"[SSE] client disconnected, stopping", flush=True)
                    return
                processed += 1
                for r in batch:
                    r["name"] = (stock_names.get(r["code"]) or
                                 future_names.get(r["code"]) or r.get("name", r["code"]))
                _elapsed = round(_t.time() - _t0, 1)
                print(f"[SSE] batch {processed}: {len(batch)} items at {_elapsed}s", flush=True)
                yield f"data: {_json.dumps({'batch': batch, 'processed': processed, 'done': False, 'elapsed': _elapsed}, ensure_ascii=False)}\n\n"
            _elapsed = round(_t.time() - _t0, 1)
            print(f"[SSE] done at {_elapsed}s", flush=True)
            yield f"data: {_json.dumps({'batch': [], 'processed': processed, 'done': True, 'elapsed': _elapsed}, ensure_ascii=False)}\n\n"
        except Exception as e:
            print(f"[SSE] error: {e}", flush=True)
            yield f"data: {_json.dumps({'error': str(e), 'done': True}, ensure_ascii=False)}\n\n"

    return StreamingResponse(event_stream(), media_type="text/event-stream")


@app.get("/api/auto-boundary")
async def api_auto_boundary(
    code: str = Query(...),
    click_date: str = Query(...),
    period: str = Query("daily"),
):
    """
    自动边界识别：根据点击位置自动扩展到最近的显著转折点。
    返回: {"start_date": "...", "end_date": "...", "bars": N}
    """
    from data_fetcher import fetch_future_kline

    _, future_names = get_name_maps()
    if code in future_names:
        df = fetch_future_kline(code, start_date="20150101", period=period)
    else:
        df = fetch_stock_kline(code, start_date="20150101", period=period)

    if df.empty:
        raise HTTPException(404, f"无法获取 {code} 的数据")

    is_intraday = period in ("1min", "5min", "30min", "60min")
    prices = df["close"].values.astype(float)
    dates = df["date"].values

    # 找到 click_date 的索引
    if is_intraday:
        try:
            click_ts = int(click_date)
            ts = dates.astype('int64') // 1_000_000_000
            click_idx = int((ts - click_ts).abs().argmin())
        except (ValueError, TypeError):
            click_dt = pd.to_datetime(click_date)
            # numpy 2.x 下 datetime64 数组与 pandas Timestamp 不可直接运算，统一转为 datetime64
            diffs = np.abs(dates - np.datetime64(click_dt))
            click_idx = int(diffs.argmin())
    else:
        click_dt = pd.to_datetime(click_date)
        diffs = np.abs(dates - np.datetime64(click_dt))
        click_idx = int(diffs.argmin())

    start_idx, end_idx = detect_boundary(prices, click_idx)

    # 格式化输出日期
    if is_intraday:
        start_str = str(dates[start_idx])[:19]
        end_str = str(dates[end_idx])[:19]
    else:
        start_str = str(dates[start_idx])[:10]
        end_str = str(dates[end_idx])[:10]

    return JSONResponse({
        "start_date": start_str,
        "end_date": end_str,
        "start_idx": start_idx,
        "end_idx": end_idx,
        "bars": end_idx - start_idx + 1,
    })


@app.post("/api/save-segment")
async def api_save_segment(request: dict):
    """保存一个走势片段"""
    segments = load_saved_segments()
    import uuid
    seg = {
        "id": str(uuid.uuid4())[:8],
        "code": request["code"],
        "name": request.get("name", request["code"]),
        "start": request["start"],
        "end": request["end"],
        "period": request.get("period", "daily"),
        "note": request.get("note", ""),
        "created_at": datetime.now().strftime("%Y-%m-%d %H:%M"),
    }
    segments.append(seg)
    save_saved_segments(segments)
    return JSONResponse({"ok": True, "segment": seg})


@app.get("/api/saved-segments")
async def api_saved_segments():
    """获取所有保存的片段"""
    return JSONResponse(load_saved_segments())


@app.delete("/api/saved-segments/{seg_id}")
async def api_delete_segment(seg_id: str):
    """删除一个保存的片段"""
    segments = load_saved_segments()
    segments = [s for s in segments if s["id"] != seg_id]
    save_saved_segments(segments)
    return JSONResponse({"ok": True})


# ---- 自选列表 API ----

@app.get("/api/watchlist")
async def api_watchlist():
    """获取自选列表"""
    items = load_watchlist()
    # 确保每个 item 有 market 字段
    for item in items:
        if "market" not in item:
            item["market"] = "stock"
    return JSONResponse(items)


@app.post("/api/watchlist")
async def api_watchlist_add(request: dict):
    """添加自选标的"""
    items = load_watchlist()
    code = request["code"]
    # 已存在则跳过
    if any(i["code"] == code for i in items):
        return JSONResponse({"ok": True, "exists": True})
    item = {
        "code": code,
        "name": request.get("name", code),
        "market": request.get("market", "stock"),
        "period": request.get("period", "daily"),
        "group": request.get("group", "默认分组"),
        "note": request.get("note", ""),
        "added_at": datetime.now().strftime("%Y-%m-%d %H:%M"),
    }
    items.append(item)
    save_watchlist(items)
    return JSONResponse({"ok": True, "item": item})


@app.put("/api/watchlist/{code}")
async def api_watchlist_update(code: str, request: dict):
    """更新自选标的（备注、分组等）"""
    items = load_watchlist()
    for item in items:
        if item["code"] == code:
            for field in ("note", "group"):
                if field in request:
                    item[field] = request[field]
            save_watchlist(items)
            return JSONResponse({"ok": True, "item": item})
    raise HTTPException(404, "未找到该自选标的")


@app.delete("/api/watchlist/{code}")
async def api_watchlist_delete(code: str):
    """从自选列表删除"""
    items = load_watchlist()
    items = [i for i in items if i["code"] != code]
    save_watchlist(items)
    return JSONResponse({"ok": True})


@app.post("/api/watchlist/batch")
async def api_watchlist_batch(request: dict):
    """批量添加自选标的"""
    items = load_watchlist()
    codes_to_add = request.get("codes", [])
    group = request.get("group", "默认分组")
    added = 0
    for entry in codes_to_add:
        code = entry["code"] if isinstance(entry, dict) else entry
        if any(i["code"] == code for i in items):
            continue
        item = {
            "code": code,
            "name": entry.get("name", code) if isinstance(entry, dict) else code,
            "market": entry.get("market", "stock") if isinstance(entry, dict) else "stock",
            "period": entry.get("period", "daily") if isinstance(entry, dict) else "daily",
            "group": group,
            "note": "",
            "added_at": datetime.now().strftime("%Y-%m-%d %H:%M"),
        }
        items.append(item)
        added += 1
    save_watchlist(items)
    return JSONResponse({"ok": True, "added": added})


@app.get("/api/watchlist/groups")
async def api_watchlist_groups():
    """获取所有自选分组列表"""
    items = load_watchlist()
    groups = set()
    for item in items:
        groups.add(item.get("group", "默认分组"))
    return JSONResponse(sorted(groups))


# ---- 实时监控 & 提醒 API ----

@app.get("/api/monitors")
async def api_monitors_list():
    """获取所有监控项"""
    return JSONResponse(alert_engine.load_monitors())


@app.post("/api/monitors")
async def api_monitors_add(request: dict):
    """从保存的走势片段创建监控项"""
    try:
        monitor = alert_engine.add_monitor(request)
        return JSONResponse({"ok": True, "monitor": monitor})
    except (KeyError, ValueError) as e:
        raise HTTPException(400, f"创建监控失败: {e}")


@app.put("/api/monitors/{monitor_id}")
async def api_monitors_update(monitor_id: str, request: dict):
    """更新监控项（阈值/频率/启停等）"""
    allowed = {"threshold", "freq_minutes", "enabled", "market", "mode", "note"}
    fields = {k: v for k, v in request.items() if k in allowed}
    m = alert_engine.update_monitor(monitor_id, **fields)
    if m is None:
        raise HTTPException(404, "监控项不存在")
    return JSONResponse({"ok": True, "monitor": m})


@app.delete("/api/monitors/{monitor_id}")
async def api_monitors_delete(monitor_id: str):
    """删除监控项"""
    if not alert_engine.delete_monitor(monitor_id):
        raise HTTPException(404, "监控项不存在")
    return JSONResponse({"ok": True})


@app.get("/api/alerts")
async def api_alerts(unread: int = Query(0), limit: int = Query(100, ge=1, le=500)):
    """获取提醒历史（最新在前），unread=1 时只返回未读"""
    alerts = alert_engine.load_alerts()
    alerts = sorted(alerts, key=lambda a: a.get("triggered_at", ""), reverse=True)
    if unread:
        alerts = [a for a in alerts if not a.get("read")]
    return JSONResponse({
        "alerts": alerts[:limit],
        "unread": alert_engine.unread_count(),
    })


@app.post("/api/alerts/{alert_id}/read")
async def api_alert_read(alert_id: str):
    """标记单条提醒已读"""
    if not alert_engine.mark_alert_read(alert_id):
        raise HTTPException(404, "提醒不存在")
    return JSONResponse({"ok": True})


@app.post("/api/alerts/read-all")
async def api_alerts_read_all():
    """全部标记已读"""
    alert_engine.mark_all_read()
    return JSONResponse({"ok": True})


@app.get("/api/stats")
async def api_stats():
    """统计信息"""
    try:
        candidates = init_candidate_pool()
        stocks = [c for c in candidates if c["type"] == "stock"]
        futures = [c for c in candidates if c["type"] == "future"]
        cache = load_cache()
        db_size = (DATA_DIR / "market_index.db")

        # 计算数据覆盖率（stock_list.csv 中的总数 vs npz 缓存中的实际数）
        sl_path = DATA_DIR / "stock_list.csv"
        total_listed = 0
        if sl_path.exists():
            total_listed = len(pd.read_csv(sl_path, dtype={"code": str}))

        return JSONResponse({
            "status": "ready",
            "stock_count": len(stocks),
            "future_count": len(futures),
            "total_count": len(candidates),
            "covered_count": len(candidates),
            "total_listed": total_listed,
            "missing_count": max(0, total_listed - len(stocks)),
            "db_size_mb": round(db_size.stat().st_size / 1024 / 1024, 1) if db_size.exists() else 0,
        })
    except Exception as e:
        return JSONResponse({"status": "error", "message": str(e)})


# ---- CTP 实时行情 ----

_ctp_engine = None       # MdEngine 实例
_ctp_settings = None     # CtpMdSettings 配置
_ctp_connected = False
CTP_CREDS_FILE = Path(__file__).parent / "data" / "ctp_creds.json"


def _save_ctp_creds(front_addr: str, broker_id: str, user_id: str, password: str):
    """保存 CTP 凭证到文件"""
    with open(CTP_CREDS_FILE, "w") as f:
        json.dump({"front_addr": front_addr, "broker_id": broker_id,
                    "user_id": user_id, "password": password}, f)


def _load_ctp_creds() -> dict | None:
    """加载保存的 CTP 凭证"""
    if CTP_CREDS_FILE.exists():
        try:
            with open(CTP_CREDS_FILE) as f:
                return json.load(f)
        except Exception:
            pass
    return None


def _start_ctp(settings=None):
    """启动 CTP 连接，可复用"""
    global _ctp_engine, _ctp_settings, _ctp_connected
    try:
        from ctp_adapter.settings import CtpMdSettings
        from ctp_adapter.md_engine import MdEngine
        from ctp_adapter.tick_store import get_tick_store
        from ctp_adapter.data_bridge import tick_to_dict
        from core.event_bus import emit

        if settings is None:
            creds = _load_ctp_creds()
            if not creds:
                return False
            settings = CtpMdSettings(
                front_addr=creds.get("front_addr", CtpMdSettings.front_addr),
                broker_id=creds.get("broker_id", "9999"),
                user_id=creds.get("user_id", ""),
                password=creds.get("password", ""),
            )

        if not settings.is_configured:
            return False

        _ctp_settings = settings
        if _ctp_engine:
            _ctp_engine.stop()

        store = get_tick_store()
        _ctp_engine = MdEngine(_ctp_settings)

        def on_tick(raw):
            d = tick_to_dict(raw)
            inst = d["InstrumentID"]
            if inst:
                store.on_tick(inst, d)

        _ctp_engine.on_tick = on_tick
        _ctp_engine.on_connected = lambda: _set_ctp_status(True)
        _ctp_engine.on_disconnected = lambda r: _set_ctp_status(False)
        store.on_bar_complete = lambda cid, bar: emit("bar.complete", cid, bar)

        _ctp_engine.start()
        return True
    except Exception as e:
        print(f"[CTP] 自动连接失败: {e}")
        return False


@app.post("/api/ctp/connect")
async def api_ctp_connect(request: dict):
    """连接 CTP 行情前置"""
    try:
        from ctp_adapter.settings import CtpMdSettings

        front_addr = request.get("front_addr", CtpMdSettings.front_addr)
        broker_id = request.get("broker_id", "9999")
        user_id = request.get("user_id", "")
        password = request.get("password", "")

        settings = CtpMdSettings(
            front_addr=front_addr, broker_id=broker_id,
            user_id=user_id, password=password,
        )

        if not settings.is_configured:
            raise ValueError("缺少 user_id 或 password")

        # 保存凭证
        _save_ctp_creds(front_addr, broker_id, user_id, password)

        if _start_ctp(settings):
            return JSONResponse({"ok": True, "message": "正在连接..."})
        else:
            return JSONResponse({"ok": False, "error": "启动失败"}, status_code=500)
    except Exception as e:
        return JSONResponse({"ok": False, "error": str(e)}, status_code=400)


@app.post("/api/ctp/disconnect")
async def api_ctp_disconnect():
    """断开 CTP 连接"""
    global _ctp_engine, _ctp_connected
    if _ctp_engine:
        _ctp_engine.stop()
        _ctp_engine = None
    _ctp_connected = False
    return JSONResponse({"ok": True})


def _set_ctp_status(connected: bool):
    global _ctp_connected
    _ctp_connected = connected


@app.get("/api/ctp/status")
async def api_ctp_status():
    """获取 CTP 连接状态"""
    from ctp_adapter.tick_store import get_tick_store
    store = get_tick_store()
    # 返回最近活跃的合约
    recent = []
    for cid in list(store._bars.keys())[-5:]:
        df = store.get_bars(cid)
        if not df.empty:
            last = df.iloc[-1]
            recent.append({
                "code": cid,
                "last_price": float(last.get("close", 0)),
                "update_time": str(last.get("date", "")),
            })
    return JSONResponse({
        "connected": _ctp_connected,
        "recent_bars": recent,
    })


@app.get("/api/ctp/stream")
async def api_ctp_stream(request: Request):
    """SSE 推送 CTP 实时 bar"""
    import json as _json
    import asyncio

    async def event_stream():
        from core.event_bus import subscribe
        queue = []

        def on_bar(cid, bar):
            queue.append({"contract": cid, "bar": {
                "date": str(bar["date"]),
                "open": bar["open"], "high": bar["high"],
                "low": bar["low"], "close": bar["close"],
                "volume": bar["volume"],
            }})

        subscribe("bar.complete", on_bar)
        try:
            while True:
                if await request.is_disconnected():
                    break
                while queue:
                    item = queue.pop(0)
                    yield f"data: {_json.dumps(item)}\n\n"
                await asyncio.sleep(0.5)
        except Exception:
            pass

    return StreamingResponse(event_stream(), media_type="text/event-stream")


# ============================================================# ============================================================
#  前端页面
# ============================================================

@app.get("/", response_class=HTMLResponse)
async def index():
    return HTMLResponse(HTML_TEMPLATE)


@app.get("/docs", response_class=HTMLResponse)
async def docs():
    """产品说明文档"""
    doc_path = Path(__file__).parent / "docs" / "说明文档.html"
    if doc_path.exists():
        return HTMLResponse(doc_path.read_text(encoding="utf-8"))
    raise HTTPException(404, "文档不存在")


# 前端上线前替换 CDN 为本地文件以防网络问题
LOCAL_JS = (Path(__file__).parent / "lightweight-charts.standalone.production.js")
if not LOCAL_JS.exists():
    # 首次启动时自动下载
    import urllib.request
    print("下载 lightweight-charts 库...")
    try:
        urllib.request.urlretrieve(
            "https://unpkg.com/lightweight-charts@4.1.3/dist/lightweight-charts.standalone.production.js",
            str(LOCAL_JS)
        )
        print("  下载完成")
    except Exception as e:
        print(f"  下载失败: {e}，将使用 CDN")

from fastapi.responses import FileResponse

@app.get("/chart-lib.js")
async def chart_lib():
    """本地提供图表库，避免 CDN 不可用"""
    if LOCAL_JS.exists():
        return FileResponse(str(LOCAL_JS), media_type="text/javascript")
    raise HTTPException(404, "chart lib not available")


@app.get("/test-chart")
async def test_chart():
    """图表库最小测试页面"""
    test_path = Path(__file__).parent / "output" / "test_chart.html"
    if test_path.exists():
        return HTMLResponse(test_path.read_text(encoding="utf-8"))
    raise HTTPException(404)


@app.get("/ui-prototype")
async def ui_prototype():
    """UI 原型预览"""
    proto_path = Path(__file__).parent / "output" / "ui_prototype.html"
    if proto_path.exists():
        return HTMLResponse(proto_path.read_text(encoding="utf-8"))
    raise HTTPException(404)



TEMPLATE_DIR = Path(__file__).parent / "templates"

def _load_template() -> str:
    """加载组件化模板并组装为完整 HTML"""
    css = (TEMPLATE_DIR / "styles.css").read_text(encoding="utf-8")
    js  = (TEMPLATE_DIR / "app.js").read_text(encoding="utf-8")
    html_body = (TEMPLATE_DIR / "index.html").read_text(encoding="utf-8")
    html_body = html_body.replace("<!-- SCRIPTS -->", "<script>" + js + "</script>")
    html_body = html_body.replace("/* === COMPONENT: styles.css === */", css)
    html_body = html_body.replace("/* === COMPONENT: app.js === */", "")
    return html_body

HTML_TEMPLATE = _load_template()

def _background_fetch_minute_data():
    """后台线程：定期拉取所有期货品种的分钟数据，持续积累缓存"""
    import time as _time
    from data_fetcher import fetch_future_kline

    # 首次等 10 秒让服务先启动
    _time.sleep(10)

    # 获取所有期货品种列表
    try:
        fl = pd.read_csv(DATA_DIR / "future_list.csv", dtype={"code": str})
        codes = fl["code"].tolist()
    except Exception:
        codes = []

    print(f"  📡 后台数据采集启动 ({len(codes)} 个期货品种，每5分钟拉取一次)")

    while True:
        for code in codes:
            try:
                # 无强制刷新，60秒内有缓存直接跳过
                fetch_future_kline(code, period="1min")
            except Exception:
                pass
            _time.sleep(2)
        _time.sleep(300)


if __name__ == "__main__":
    import os
    import socket
    import threading

    is_render = os.getenv("RENDER", "") == "true"
    port = int(os.getenv("PORT", "8765"))

    if not is_render:
        hostname = socket.gethostname()
        print(f"\n  K线相似匹配 Web 应用 v0.3")
        print(f"  本地访问: http://localhost:{port}")
        print(f"  局域网访问: http://{hostname}.local:{port}")
        print(f"  说明文档: http://localhost:{port}/docs")
        print(f"  按 Ctrl+C 停止\n")

    alert_engine.start_alert_engine()

    if not is_render:
        # 本地环境：后台持续拉取期货分钟数据 + CTP 自动连接
        threading.Thread(target=_background_fetch_minute_data, daemon=True).start()
        if _start_ctp():
            print("  ✅ CTP 行情自动连接中...")
        else:
            print("  💡 CTP 未配置，可在页面右上角手动连接")
        print()

    uvicorn.run(app, host="0.0.0.0", port=port, log_level="warning")
