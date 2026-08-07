console.log('🚀 K线相似匹配 v0.2 启动');

// ---- 状态 ----
let currentCode = null;
let currentPeriod = 'daily';
const periodNames = {'1min':'1分钟','5min':'5分钟','30min':'30分钟','60min':'60分钟','daily':'日线','weekly':'周线','monthly':'月线'};
let chartData = [];
let chart = null;
let candleSeries = null;
let highlightSeries = null;
let chart2 = null;
let candleSeries2 = null;
let _compareMode = false;
let selectedStart = null;
let selectedEnd = null;
// 对比模式专用快照：搜索发起时固化，不受后续 viewStock 等操作影响
let _compareCtx = null;

// ---- 工具 ----
function $(id) { return document.getElementById(id); }
function log(msg) { console.log('[APP]', msg); }
function escHtml(s) { return String(s).replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/>/g,'&gt;').replace(/'/g,'&#39;').replace(/"/g,'&quot;'); }
function escUrl(s) { return encodeURIComponent(String(s)); }

// 安全的 fetch 封装
function safeFetch(url, opts) {
  if (!url) {
    log('ERROR: fetch called with empty URL');
    return Promise.reject(new Error('Empty URL'));
  }
  return fetch(url, opts).catch(function(e) {
    log('Fetch error: ' + e.message + ' | URL: ' + String(url).substring(0,200));
    throw e;
  });
}

function showError(msg) {
  log('ERROR: ' + msg);
  $('search-results').innerHTML = '<div class="empty" style="color:#e94560">⚠️ ' + msg + '</div>';
}

// ---- K线图 ----
function createCandleChart() {
  const el = $('chart');
  if (!el) {
    setTimeout(createCandleChart, 200);
    return;
  }

  if (typeof LightweightCharts === 'undefined' && typeof createChart === 'undefined') {
    setTimeout(createCandleChart, 300);
    return;
  }

  // 容器尺寸为0时使用 fallback，后续 ResizeObserver 会更新为真实尺寸
  var cw = el.clientWidth || 800;
  var ch = el.clientHeight || 400;
  console.log('[DEBUG] createCandleChart: el.clientWidth=' + el.clientWidth + ' cw=' + cw + ' ch=' + ch);

  const cc = (typeof createChart !== 'undefined') ? createChart : LightweightCharts.createChart;

  chart = cc(el, {
    layout: { background: { color: '#13132b' }, textColor: '#aaa' },
    grid: { vertLines: { color: '#1a1a3e' }, horzLines: { color: '#1a1a3e' } },
    crosshair: { mode: 1 },
    rightPriceScale: { borderColor: '#2a2a4e', fixBottomEdge: true, minimumWidth: 72 },
    timeScale: { borderColor: '#2a2a4e', timeVisible: true, fontSize: 11, fixLeftEdge: true, fixRightEdge: true, barSpacing: 10 },
    width: cw,
    height: ch,
  });

  candleSeries = chart.addCandlestickSeries({
    upColor: '#e94560', downColor: '#26a69a',
    borderUpColor: '#e94560', borderDownColor: '#26a69a',
    wickUpColor: '#e94560', wickDownColor: '#26a69a',
  });

  // ResizeObserver 自动适配容器尺寸
  if (window.ResizeObserver) {
    new ResizeObserver(function() { resizeCharts(); }).observe(el);
  }

  // 高亮区域（半透明背景）
  highlightSeries = chart.addHistogramSeries({
    color: 'rgba(233,69,96,0.25)',
    priceFormat: { type: 'volume' },
    priceScaleId: 'overlay',
  });
  // 隐藏 overlay 价格轴
  chart.priceScale('overlay').applyOptions({ visible: false });

  // 点击选日期
  chart.subscribeClick(function(param) {
    if (!param.time || !chartData.length) return;
    const t = param.time;
    const tDisplay = timeToDateStr(t);

    // 自动边界模式: 点击一个位置自动识别整个形态段
    if (_autoBoundaryMode) {
      detectAutoBoundary(t);
      return;
    }

    if (!selectedStart || (selectedStart && selectedEnd)) {
      // 重新选择起点
      selectedStart = t;
      selectedEnd = null;
      $('date-start').value = tDisplay;
      $('date-end').value = '';
      $('hint').innerHTML = '👆 起点已选: <b>' + tDisplay + '</b>，现在<b>点击终点</b>';
      $('hint').className = 'hint';
    } else if (!selectedEnd) {
      if (t > selectedStart) {
        selectedEnd = t;
        $('date-end').value = tDisplay;
        var bars = countSelectedBars();
        $('hint').innerHTML = '✅ 已选择 <b>' + bars + ' 根</b>K线 (' + timeToDateStr(selectedStart) + ' ~ ' + tDisplay + ')';
        $('hint').className = 'hint done';
      } else if (t < selectedStart) {
        // 点击更早的日期，重新设起点
        selectedStart = t;
        $('date-start').value = tDisplay;
        $('hint').innerHTML = '👆 起点改为: <b>' + tDisplay + '</b>，请点击终点';
        $('hint').className = 'hint';
      }
    }

    refreshHighlight();
    refreshMarkers();
  });

  // 时间轴变化时同步 MACD
  chart.timeScale().subscribeVisibleLogicalRangeChange(syncMACDTimeScale);

  log('Chart created OK');
}

function resizeCharts() {
  if (chart) {
    var el = $('chart');
    if (el && el.clientWidth > 0) {
      console.log('[DEBUG] resizeCharts: chart el.clientWidth=' + el.clientWidth + ' el.clientHeight=' + el.clientHeight);
      chart.applyOptions({ width: el.clientWidth, height: el.clientHeight });
    }
  }
  if (macdChart) {
    var me = $('macd-chart');
    if (me && me.clientWidth > 0) {
      console.log('[DEBUG] resizeCharts: macd el.clientWidth=' + me.clientWidth + ' el.clientHeight=' + me.clientHeight);
      macdChart.applyOptions({ width: me.clientWidth, height: me.clientHeight });
    }
  }
}

function isIntraday() { return ['1min','5min','30min','60min'].indexOf(currentPeriod) >= 0; }
function timeToDateStr(t) {
  // Unix 时间戳 → "YYYY-MM-DD"；字符串直接返回
  if (typeof t === 'number') {
    var d = new Date(t * 1000);
    return d.getFullYear() + '-' + String(d.getMonth()+1).padStart(2,'0') + '-' + String(d.getDate()).padStart(2,'0');
  }
  return String(t).slice(0, 10);
}
function countDays(a, b) {
  if (typeof a === 'number') a = timeToDateStr(a);
  if (typeof b === 'number') b = timeToDateStr(b);
  const days = Math.round((new Date(b) - new Date(a)) / 86400000);
  return days + 1;
}
function countSelectedBars() {
  if (!chartData || !chartData.length || !selectedStart || !selectedEnd) return 0;
  var cnt = 0;
  for (var i = 0; i < chartData.length; i++) {
    var t = chartData[i].time;
    if (typeof selectedStart === 'number' && typeof t === 'number') {
      if (t >= selectedStart && t <= selectedEnd) cnt++;
    } else {
      var ts = typeof t === 'number' ? t : (new Date(String(t)).getTime() / 1000);
      var ss = typeof selectedStart === 'number' ? selectedStart : (new Date(String(selectedStart)).getTime() / 1000);
      var se = typeof selectedEnd === 'number' ? selectedEnd : (new Date(String(selectedEnd)).getTime() / 1000);
      if (ts >= ss && ts <= se) cnt++;
    }
  }
  return cnt;
}

function refreshMarkers() {
  if (!candleSeries) return;
  const markers = [];
  if (selectedStart) {
    markers.push({
      time: selectedStart, position: 'aboveBar',
      color: '#00ff88', shape: 'arrowDown', size: 3,
      text: ' 起点 ' + selectedStart
    });
  }
  if (selectedEnd) {
    markers.push({
      time: selectedEnd, position: 'belowBar',
      color: '#ff4466', shape: 'arrowUp', size: 3,
      text: ' 终点 ' + selectedEnd
    });
  }
  candleSeries.setMarkers(markers);
}

function refreshHighlight() {
  if (!highlightSeries) return;
  if (selectedStart && selectedEnd) {
    // 在选定范围绘制高亮柱
    const data = chartData.map(function(d) {
      const inRange = d.time >= selectedStart && d.time <= selectedEnd;
      // 用 price 最大值作为柱高参照
      return { time: d.time, value: inRange ? d.high * 1.2 : 0, color: inRange ? 'rgba(233,69,96,0.25)' : 'rgba(0,0,0,0)' };
    });
    highlightSeries.setData(data);
  } else if (selectedStart && !selectedEnd) {
    // 只高亮起点那一天
    const data = chartData.map(function(d) {
      return { time: d.time, value: d.time === selectedStart ? d.high * 1.2 : 0, color: d.time === selectedStart ? 'rgba(0,255,136,0.4)' : 'rgba(0,0,0,0)' };
    });
    highlightSeries.setData(data);
  } else {
    highlightSeries.setData(chartData.map(function(d) { return { time: d.time, value: 0, color: 'rgba(0,0,0,0)' }; }));
  }
}

function resetSelection() {
  selectedStart = null;
  selectedEnd = null;
  $('date-start').value = '';
  $('date-end').value = '';
  $('hint').innerHTML = '👆 <b>在K线图上点击起点</b>，再点击终点来选择走势段';
  $('hint').className = 'hint';
  refreshMarkers();
  refreshHighlight();
}

function onDateInput() {
  var s = $('date-start').value;
  var e = $('date-end').value;
  if (s) selectedStart = s;
  if (e) selectedEnd = e;
  if (s && e) {
    var bars = countSelectedBars();
    $('hint').innerHTML = '✅ 已选择 <b>' + bars + ' 根</b>K线 (' + s + ' ~ ' + e + ')';
    $('hint').className = 'hint done';
  }
  refreshHighlight();
  refreshMarkers();
}

// ---- 在主图查看结果标的 ----
async function viewStock(code, type, matchStart, matchEnd) {
  log('viewStock: ' + code + ' (' + type + ')');

  // 期货使用 futures_zh_daily_sina 接口，通过专门的 API
  var apiUrl = '/api/kline?code=' + escUrl(code) + '&period=' + escUrl(currentPeriod);
  if (type === 'future') apiUrl += '&market=future';

  try {
    var resp = await fetch(apiUrl);
    var kdata = await resp.json();
    if (!kdata.data || !kdata.data.length) { showToast('无法获取该标的K线数据', true); return; }

    _loadChartFromKdata(code, kdata, matchStart, matchEnd);
  } catch (err) {
    showToast('加载失败: ' + err.message, true);
  }
}

// 轻量查看：加载标的图表，定位到匹配段（历史回测用实际索引，当前选股用最近N根）
// 点击搜索结果 → 分屏对比：左=查询标的，右=匹配标的
async function quickViewResult(code, type, matchDays, startIdx, endIdx) {
  console.log('[quickView] START', code, type, matchDays, startIdx, endIdx);
  var elId = 'shape-r-' + code.replace(/[^a-zA-Z0-9]/g, '_');
  var el = document.getElementById(elId);
  if (el) { el.style.opacity = '0.6'; el.style.borderColor = '#4fc3f7'; }
  showToast('📈 加载中: ' + code);

  // 使用对比快照（搜索发起时固化），避免 viewStock 污染
  var _ctx = _compareCtx || {};
  var queryCode = _ctx.code || currentCode;
  var queryData = _ctx.data ? _ctx.data.slice() : (chartData ? chartData.slice() : []);
  var queryStart = _ctx.start !== undefined ? _ctx.start : selectedStart;
  var queryEnd = _ctx.end !== undefined ? _ctx.end : selectedEnd;

  var apiUrl = '/api/kline?code=' + escUrl(code) + '&period=' + escUrl(currentPeriod);
  if (type === 'future') apiUrl += '&market=future';
  try {
    var resp = await fetch(apiUrl);
    if (!resp.ok) { showToast(code + ' 加载失败', true); return; }
    var kdata = await resp.json();
    if (!kdata.data || !kdata.data.length) { showToast(code + ' 无数据', true); return; }

    var mData = kdata.data.map(function(d) {
      return { time: d.time, open: d.open, high: d.high, low: d.low, close: d.close };
    });

    enterCompareMode(queryCode, queryData, queryStart, queryEnd, code, mData, kdata.name || code, matchDays, startIdx, endIdx);
  } catch (err) {
    showToast('加载失败: ' + err.message, true);
  }
}

// ---- 分屏对比 ----

function enterCompareMode(qCode, qData, qStart, qEnd, mCode, mData, mName, matchDays, startIdx, endIdx) {
  console.log('[compare] enterCompareMode');
  if (_compareMode) { closeCompareView(); }
  _compareMode = true;

  var chartPanel = document.querySelector('.chart-panel');
  if (!chartPanel) return;

  var wrapper = $('charts-wrapper');
  // 保存原始 flex 方向以便恢复
  wrapper._origFlexDirection = wrapper.style.flexDirection || '';
  wrapper.style.flexDirection = 'row';

  // 左列：flex=1 自动分配宽度
  var leftCol = $('chart-left-col');
  leftCol.style.flex = '1';
  leftCol.style.minWidth = '300px';
  $('chart').style.marginBottom = '0';

  // 右列：flex=1，与左列并排
  var rightCol = document.createElement('div');
  rightCol.id = 'chart-right-col';
  rightCol.style.cssText = 'flex:1;display:flex;flex-direction:column;min-height:0;min-width:300px;gap:0';
  wrapper.appendChild(rightCol);

  var c2 = document.createElement('div');
  c2.id = 'chart2';
  c2.style.cssText = 'flex:1;background:#13132b;margin-bottom:0;min-height:200px';
  rightCol.appendChild(c2);

  var m2 = document.createElement('div');
  m2.id = 'macd-chart2';
  m2.style.cssText = 'height:130px;min-height:130px;background:#13132b;position:relative;flex:none';
  m2.innerHTML = '<div style=\"position:absolute;top:4px;left:8px;font-size:10px;color:#888;z-index:5\">MACD (12, 26, 9)</div>';
  rightCol.appendChild(m2);

  // 关闭按钮条
  var bar = document.createElement('div');
  bar.id = 'compare-close-bar';
  bar.style.cssText = 'display:flex;justify-content:center;gap:8px;padding:4px 0;background:#16213e;flex:none;position:relative;z-index:10';
  bar.innerHTML = '<span style="font-size:12px;color:#e94560">' + qCode + ' ← 查询 | 匹配 → ' + mCode + ' ' + mName + '</span>' +
    '<button onclick="closeCompareView()" style="background:#e94560;color:#fff;border:none;padding:4px 14px;border-radius:3px;cursor:pointer;font-size:12px">✕ 关闭对比</button>';
  chartPanel.appendChild(bar);

  // 左图：设置为查询标的数据 + 缩放到选中区域
  chartData = qData; currentCode = qCode;
  selectedStart = qStart; selectedEnd = qEnd;
  if (candleSeries) candleSeries.setData(qData);
  updateMACD(qData);
  refreshMarkers(); refreshHighlight();
  if (qStart && qEnd && chartData.length > 0) {
    for (var i = 0; i < chartData.length; i++) {
      if (chartData[i].time === qStart) var qSi = i;
      if (chartData[i].time === qEnd) var qEi = i;
    }
    if (typeof qSi !== 'undefined' && typeof qEi !== 'undefined' && qSi >= 0 && qEi >= qSi) {
      var qPad = Math.max(1, Math.floor((qEi - qSi) * 0.1));
      try { chart.timeScale().setVisibleLogicalRange({ from: Math.max(0, qSi - qPad), to: Math.min(chartData.length - 1, qEi + qPad) }); } catch(e) {}
    }
  }

  // 延迟初始化右图，等 DOM 布局完成
  var retries = 0;
  function tryInit() {
    var c2el = $('chart2');
    var c2w = c2el ? c2el.clientWidth : 0;
    var c2h = c2el ? c2el.clientHeight : 0;
    if (c2w > 0 && c2h > 0) {
      initChart2(mData, matchDays, startIdx, endIdx, c2w, c2h);
    } else if (retries < 10) {
      retries++;
      requestAnimationFrame(tryInit);
    } else {
      // 最终 fallback
      initChart2(mData, matchDays, startIdx, endIdx, 400, 300);
    }
  }
  requestAnimationFrame(tryInit);

  // 调整左图尺寸
  var c1w = $('chart').clientWidth;
  var c1h = $('chart').clientHeight || 400;
  if (chart && c1w > 0) chart.applyOptions({ width: c1w, height: c1h });
  if (macdChart) {
    var mel = $('macd-chart');
    if (mel && mel.clientWidth > 0) macdChart.applyOptions({ width: mel.clientWidth, height: mel.clientHeight });
  }
}

function initChart2(mData, matchDays, startIdx, endIdx, w, h) {
  var el = $('chart2');
  if (!el) { console.error('[initChart2] chart2 el not found'); return; }
  w = w || el.clientWidth || 400;
  h = h || el.clientHeight || 400;
  if (w <= 0 || h <= 0) {
    // 容器尚未布局，延迟重试
    var _rii = initChart2._retries || 0;
    if (_rii < 10) {
      initChart2._retries = _rii + 1;
      requestAnimationFrame(function() { initChart2(mData, matchDays, startIdx, endIdx, w, h); });
      return;
    }
    w = Math.max(w, 400); h = Math.max(h, 300);
  }
  initChart2._retries = 0;

  console.log('[initChart2] w=' + w + ' h=' + h + ' data=' + mData.length);
  var cc = (typeof createChart !== 'undefined') ? createChart : LightweightCharts.createChart;

  try {
    chart2 = cc(el, {
      layout: { background: { color: '#13132b' }, textColor: '#aaa' },
      grid: { vertLines: { color: '#1a1a3e' }, horzLines: { color: '#1a1a3e' } },
      crosshair: { mode: 1 },
      rightPriceScale: { borderColor: '#2a2a4e', minimumWidth: 72 },
      timeScale: { borderColor: '#2a2a4e', timeVisible: true, fontSize: 11 },
      width: w, height: h,
    });
    candleSeries2 = chart2.addCandlestickSeries({
      upColor: '#e94560', downColor: '#26a69a',
      borderUpColor: '#e94560', borderDownColor: '#26a69a',
      wickUpColor: '#e94560', wickDownColor: '#26a69a',
    });
    candleSeries2.setData(mData);
    console.log('[initChart2] chart created OK');

    var n = mData.length;
    var isHistory = (startIdx !== undefined && endIdx !== undefined && startIdx >= 0 && endIdx > startIdx);
    var hlStart, hlEnd;
    if (isHistory && endIdx < n) {
      hlStart = startIdx; hlEnd = endIdx;
    } else if (matchDays > 0) {
      hlStart = Math.max(0, n - matchDays); hlEnd = n - 1;
    } else {
      hlStart = 0; hlEnd = n - 1;
    }

    // 高亮匹配段背景
    var hlSeries = chart2.addHistogramSeries({
      color: 'rgba(233,69,96,0.25)',
      priceFormat: { type: 'volume' },
      priceScaleId: 'overlay2',
    });
    chart2.priceScale('overlay2').applyOptions({ visible: false });
    var hlData = mData.map(function(d, i) {
      return { time: d.time, value: (i >= hlStart && i <= hlEnd) ? d.high * 1.2 : 0,
               color: (i >= hlStart && i <= hlEnd) ? 'rgba(233,69,96,0.25)' : 'rgba(0,0,0,0)' };
    });
    hlSeries.setData(hlData);

    // 起止标记
    candleSeries2.setMarkers([
      { time: mData[hlStart].time, position: 'aboveBar', color: '#00ff88', shape: 'arrowDown', size: 2, text: '匹配起点' },
      { time: mData[hlEnd].time, position: 'belowBar', color: '#ff4466', shape: 'arrowUp', size: 2, text: '匹配终点' },
    ]);

    // 缩放到匹配段
    var pad = Math.max(1, Math.floor((hlEnd - hlStart) * 0.1));
    try { chart2.timeScale().setVisibleLogicalRange({ from: Math.max(0, hlStart - pad), to: Math.min(n - 1, hlEnd + pad) }); } catch(e) {}

    // 右图独立 MACD + 与 chart2 时间轴同步
    initMACDChart2(mData);
    if (chart2 && macdChart2) {
      chart2.timeScale().subscribeVisibleLogicalRangeChange(function(range) {
        if (range && macdChart2) {
          try { macdChart2.timeScale().setVisibleLogicalRange(range); } catch(e) {}
        }
      });
    }
  } catch(e) {
    console.error('[initChart2] error:', e);
    el.innerHTML = '<span style="color:red;padding:20px">图表加载失败: ' + e.message + '</span>';
  }
}

var macdChart2 = null;
function initMACDChart2(data) {
  var el = $('macd-chart2');
  if (!el) return;
  var cc = (typeof createChart !== 'undefined') ? createChart : LightweightCharts.createChart;
  macdChart2 = cc(el, {
    layout: { background: { color: '#13132b' }, textColor: '#888' },
    grid: { vertLines: { color: '#1a1a3e' }, horzLines: { color: '#1a1a3e' } },
    crosshair: { mode: 0 },
    rightPriceScale: { borderColor: '#2a2a4e', scaleMargins: { top: 0.1, bottom: 0.1 } },
    timeScale: { borderColor: '#2a2a4e', timeVisible: false },
    handleScroll: { vertTouchDrag: false, horzTouchDrag: false, mouseWheel: false, pressedMouseMove: false },
    handleScale: { axisPressedMouseMove: false, mouseWheel: false, pinch: false },
    width: el.clientWidth, height: el.clientHeight,
  });
  var closes = data.map(function(d) { return d.close; });
  var macd = calcMACD(data);
  var histData = [], difData = [], deaData = [];
  for (var i = 0; i < data.length; i++) {
    var h = macd.histogram[i];
    histData.push({ time: data[i].time, value: h, color: h >= 0 ? 'rgba(38,166,154,0.7)' : 'rgba(233,69,96,0.7)' });
    if (isFinite(macd.dif[i])) difData.push({ time: data[i].time, value: macd.dif[i] });
    if (isFinite(macd.dea[i])) deaData.push({ time: data[i].time, value: macd.dea[i] });
  }
  var histS = macdChart2.addHistogramSeries({ color: '#26a69a', priceFormat: { type: 'custom', formatter: function(v) { return v.toFixed(4); } } });
  var difS = macdChart2.addLineSeries({ color: '#e94560', lineWidth: 1, priceFormat: { type: 'custom', formatter: function(v) { return v.toFixed(4); } } });
  var deaS = macdChart2.addLineSeries({ color: '#4fc3f7', lineWidth: 1, priceFormat: { type: 'custom', formatter: function(v) { return v.toFixed(4); } } });
  histS.setData(histData); difS.setData(difData); deaS.setData(deaData);
  macdChart2.timeScale().fitContent();
}

function closeCompareView() {
  // ★ 先清理图表实例，再摘 DOM（避免对已脱离文档的容器操作）
  if (chart2) { chart2.remove(); chart2 = null; candleSeries2 = null; }
  if (macdChart2) { macdChart2.remove(); macdChart2 = null; }

  var rc = $('chart-right-col'); if (rc) rc.remove();
  var bar = $('compare-close-bar'); if (bar) bar.remove();

  // 恢复 wrapper 布局
  var wrapper = $('charts-wrapper');
  wrapper.style.flexDirection = wrapper._origFlexDirection || '';
  wrapper.style.position = '';

  var leftCol = $('chart-left-col');
  leftCol.style.flex = '1';
  leftCol.style.minWidth = '';
  $('chart').style.marginBottom = '';

  _compareMode = false;

  // 调整左图回全宽
  var c1 = $('chart');
  if (chart && c1.clientWidth > 0) chart.applyOptions({ width: c1.clientWidth, height: c1.clientHeight });
  var mel = $('macd-chart');
  if (macdChart && mel && mel.clientWidth > 0) macdChart.applyOptions({ width: mel.clientWidth, height: mel.clientHeight });
}

// 共享的图表数据加载逻辑
function _loadChartFromKdata(code, kdata, matchStart, matchEnd) {
  try {
    currentCode = code;
    chartData = kdata.data.map(function(d) {
      return { time: d.time, open: d.open, high: d.high, low: d.low, close: d.close };
    });

    $('stock-input').value = code + ' ' + (kdata.name || '');
    try { candleSeries.setData(chartData); } catch(e) { log('setData error: ' + e.message); }
    updateMACD(chartData);
  } catch(e) { log('_loadChartFromKdata error: ' + e.message); return; }

  var n = chartData.length;

  // 如果有匹配日期参数，定位到匹配段
  if (matchStart && matchEnd) {
    // 检测是否为纯数字索引（历史回测模式）
    var ms = isIntraday() ? Number(matchStart) : (typeof matchStart === 'number' ? matchStart : String(matchStart));
    var me = isIntraday() ? Number(matchEnd) : (typeof matchEnd === 'number' ? matchEnd : String(matchEnd));

    // 非日期字符串（如 "最近"、"20天"）→ 跳过匹配直接显示近期
    var isDateLike = false;
    if (typeof matchStart === 'string') {
      isDateLike = /^\d{4}-\d{2}-\d{2}/.test(matchStart) || /^\d{10}$/.test(matchStart);
    }
    if (typeof matchStart === 'number') isDateLike = true;

    if (!isDateLike) {
      // 非日期格式（"最近"、"20天"）：跳过匹配
      matchStart = null;
      matchEnd = null;
    }
  }

  if (matchStart && matchEnd) {
    // 统一转为数字（Unix 秒时间戳），与 ct 口径一致，避免 number >= "2024-09-01" → NaN
    var ms, me;
    if (typeof matchStart === 'string' && matchStart.indexOf(' ') > 0) {
      ms = new Date(matchStart.replace(' ', 'T')).getTime() / 1000;
      me = new Date(matchEnd.replace(' ', 'T')).getTime() / 1000;
    } else if (typeof matchStart === 'number') {
      ms = matchStart; me = matchEnd;
    } else {
      ms = new Date(String(matchStart)).getTime() / 1000;
      me = new Date(String(matchEnd)).getTime() / 1000;
    }
    var matchIdxStart = -1, matchIdxEnd = -1;
    for (var i = 0; i < chartData.length; i++) {
      var ct = typeof chartData[i].time === 'number' ? chartData[i].time : (new Date(chartData[i].time).getTime() / 1000);
      if (matchIdxStart < 0 && ct >= ms) matchIdxStart = i;
      if (ct <= me) matchIdxEnd = i;
    }
    if (matchIdxStart >= 0 && matchIdxEnd >= matchIdxStart) {
      selectedStart = chartData[matchIdxStart].time;
      if (matchIdxEnd > n - 1) matchIdxEnd = n - 1;
      selectedEnd = chartData[matchIdxEnd].time;
      var pad = Math.max(2, Math.floor((matchIdxEnd - matchIdxStart) * 0.05));
      var from = Math.max(0, matchIdxStart - pad * 2);
      var to = Math.min(n - 1, matchIdxEnd);
      try { chart.timeScale().setVisibleLogicalRange({ from: from, to: to }); } catch(e) {}
    } else {
      _setDefaultRange(n);
    }
  } else {
    _setDefaultRange(n);
  }

  try {
    var selBars = countSelectedBars();
    refreshMarkers();
    refreshHighlight();
    $('date-start').value = timeToDateStr(selectedStart);
    $('date-end').value = timeToDateStr(selectedEnd);
    $('query-info').textContent = kdata.count + ' 条 | ' + timeToDateStr(chartData[0].time) + ' ~ ' + timeToDateStr(chartData[n-1].time) + ' | ' + periodNames[currentPeriod];
    $('hint').innerHTML = '✅ 已加载 <b>' + code + '</b>，选中 <b>' + selBars + ' 根</b>K线';
    $('hint').className = 'hint done';
    updateWatchlistBtn();
    resizeCharts();
  } catch(e) { log('_loadChartFromKdata UI error: ' + e.message); }
}

function _setDefaultRange(n) {
  var defaultBars = isIntraday() ? Math.min(200, n) : (
    currentPeriod === 'weekly' ? Math.min(35, n) :
    currentPeriod === 'monthly' ? Math.min(8, n) : Math.min(160, n)
  );
  try {
    chart.timeScale().setVisibleLogicalRange({ from: n - defaultBars, to: n - 1 });
  } catch(e) {
    chart.timeScale().fitContent();
  }
  if (isIntraday()) {
    selectedStart = chartData[0].time;
    selectedEnd = chartData[n - 1].time;
  } else {
    selectedStart = chartData[Math.max(0, n - defaultBars)].time;
    selectedEnd = chartData[n - 1].time;
  }
}

window.addEventListener('resize', function() {
  resizeCharts();
  if (chart2) {
    var el2 = $('chart2');
    if (el2) chart2.applyOptions({ width: el2.clientWidth, height: el2.clientHeight });
  }
  if (macdChart2) {
    var mel2 = $('macd-chart2');
    if (mel2) macdChart2.applyOptions({ width: mel2.clientWidth, height: mel2.clientHeight });
  }
});

function onPeriodChange() {
  currentPeriod = $('period-selector').value;
  loadSavedSegments();  // 刷新已保存列表（按周期过滤）
  // 保存当前选择的日期范围，切换后恢复
  var savedStart = selectedStart;
  var savedEnd = selectedEnd;
  if (currentCode) {
    loadStock().then(function() {
      if (savedStart && savedEnd) {
        restoreSelection(savedStart, savedEnd);
      }
    });
  }
}

function restoreSelection(startVal, endVal) {
  // 在新数据中找到最接近的 K 线位置
  if (!chartData || !chartData.length) return;
  var targetStart = typeof startVal === 'number' ? startVal : new Date(startVal).getTime() / 1000;
  var targetEnd = typeof endVal === 'number' ? endVal : new Date(endVal).getTime() / 1000;

  var bestStart = null, bestEnd = null;
  var minStartDiff = Infinity, minEndDiff = Infinity;

  for (var i = 0; i < chartData.length; i++) {
    var t = chartData[i].time;
    var ct = typeof t === 'number' ? t : new Date(t).getTime() / 1000;
    var diffS = Math.abs(ct - targetStart);
    var diffE = Math.abs(ct - targetEnd);
    if (diffS < minStartDiff) { minStartDiff = diffS; bestStart = chartData[i]; }
    if (diffE < minEndDiff) { minEndDiff = diffE; bestEnd = chartData[i]; }
  }

  if (bestStart && bestEnd) {
    selectedStart = bestStart.time;
    selectedEnd = bestEnd.time;
    $('date-start').value = timeToDateStr(selectedStart);
    $('date-end').value = timeToDateStr(selectedEnd);
    refreshMarkers();
    refreshHighlight();
    var bars = countSelectedBars();
    $('hint').innerHTML = '✅ 已切换周期，选中 <b>' + bars + ' 根</b>K线 (' + timeToDateStr(selectedStart) + ' ~ ' + timeToDateStr(selectedEnd) + ', ' + periodNames[currentPeriod] + ')';
    $('hint').className = 'hint done';
  }
}

// ---- 加载股票 ----
async function loadStock() {
  const input = $('stock-input').value.trim();
  if (!input) return;
  log('loadStock: ' + input);

  try {
    const resp = await fetch('/api/stocks?q=' + encodeURIComponent(input));
    const stocks = await resp.json();
    log('stocks found: ' + stocks.length);

    if (!stocks.length) {
      showError('未找到股票: ' + input);
      return;
    }

    const stock = stocks[0];
    currentCode = stock.code;
    $('stock-input').value = stock.code + ' ' + stock.name;
    var stockMarket = stock.market || 'stock';

    // 加载K线
    currentPeriod = $('period-selector').value;
    log('Loading kline for ' + stock.code + ' market=' + stockMarket + ' period=' + currentPeriod);
    var klineUrl = '/api/kline?code=' + escUrl(stock.code) + '&period=' + escUrl(currentPeriod);
    if (stockMarket === 'future') klineUrl += '&market=future';
    const kresp = await fetch(klineUrl);
    const kdata = await kresp.json();
    log('Kline loaded: ' + kdata.count + ' bars');

    chartData = kdata.data.map(function(d) {
      return { time: d.time, open: d.open, high: d.high, low: d.low, close: d.close };
    });

    if (!chart) createCandleChart();

    // 等待 chart 创建完成（createCandleChart 现在是同步的，此循环为防御）
    let retries = 0;
    while (!candleSeries && retries < 30) {
      await new Promise(r => setTimeout(r, 100));
      retries++;
      if (!candleSeries && retries % 5 === 0) createCandleChart();
    }

    if (!candleSeries) {
      showError('图表初始化失败，请刷新页面重试');
      return;
    }

    candleSeries.setData(chartData);
    updateMACD(chartData);

    // 默认显示近期（日线8个月 ~160条，周线35，月线8，分钟级200条）
    const n = chartData.length;
    const defaultBars = isIntraday() ? Math.min(200, n) : (
      currentPeriod === 'weekly' ? Math.min(35, n) :
      currentPeriod === 'monthly' ? Math.min(8, n) : Math.min(160, n)
    );
    try {
      chart.timeScale().setVisibleLogicalRange({ from: n - defaultBars, to: n - 1 });
    } catch(e) {
      chart.timeScale().fitContent();
    }

    // 默认选段
    if (isIntraday()) {
      selectedStart = chartData[0].time;
      selectedEnd = chartData[n - 1].time;
    } else if (n > defaultBars) {
      selectedStart = chartData[n - defaultBars].time;
      selectedEnd = chartData[n - 1].time;
    } else {
      selectedStart = chartData[0].time;
      selectedEnd = chartData[n - 1].time;
    }
    refreshMarkers();
    $('date-start').value = timeToDateStr(selectedStart);
    $('date-end').value = timeToDateStr(selectedEnd);
    $('query-info').textContent = kdata.count + ' 条 | ' + kdata.start + ' ~ ' + kdata.end + ' | ' + periodNames[currentPeriod];
    var loadBars = countSelectedBars();
    $('hint').innerHTML = '✅ 已加载 <b>' + currentCode + '</b>，选中 <b>' + loadBars + ' 根</b>K线，可调整范围或搜索';
    $('hint').className = 'hint done';

    updateWatchlistBtn();
    resizeCharts();
    log('Stock loaded OK');
  } catch (err) {
    log('loadStock error: ' + err.message);
    showError('加载失败: ' + err.message);
  }
}

// ---- 搜索 ----
var _searchRunning = false;

function renderResultItems(list) {
  var typeTag = function(t) {
    return t === 'future' ? '<span style="background:#b8860b;color:#fff;font-size:10px;padding:1px 5px;border-radius:3px;margin-left:4px">期货</span>' : '';
  };
  var html = '';
  (list || []).forEach(function(r) {
    // 格式化日期：去掉 ISO T 符号
    var ms = String(r.match_start || '').replace('T', ' ');
    var me = String(r.match_end || '').replace('T', ' ');
    html += '<div class="result-item">' +
      '<div style="display:flex;justify-content:space-between;align-items:center" onclick="showCompare(event,\'' + r.code + "','" + r.match_start + "','" + r.match_end + "'," + r.score + ",'" + r.name + "'," + r.pearson_corr + ',\'' + r.type + '\')">' +
      '<div style="flex:1">' +
      '<div class="result-header"><span class="result-score">' + r.score + '%</span>' +
      '<span class="result-name">' + r.code + ' ' + r.name + typeTag(r.type) + '</span></div>' +
      '<div class="result-dates">' + ms + ' ~ ' + me + ' | DTW=' + r.dtw_dist + ' r=' + r.pearson_corr + '</div>' +
      '<div class="result-bar"><div class="result-bar-fill" style="width:' + r.score + '%"></div></div>' +
      '</div>' +
      '<div style="display:flex;flex-direction:column;gap:4px;margin-left:8px">' +
      '<button onclick="event.stopPropagation();quickViewResult(\'' + r.code + "','" + r.type + "'," + (r.match_days||0) + ',undefined,undefined)" style="background:#0f3460;color:#4fc3f7;border:1px solid #1a5080;padding:4px 8px;border-radius:3px;cursor:pointer;font-size:11px;white-space:nowrap">📊 分屏</button>' +
      '<button onclick="event.stopPropagation();viewStock(\'' + r.code + "','" + r.type + "','" + escHtml(String(r.match_start||'')) + "','" + escHtml(String(r.match_end||'')) + '\')" style="background:#1a3e2a;color:#4ade80;border:1px solid #2a5e3a;padding:4px 8px;border-radius:3px;cursor:pointer;font-size:11px;white-space:nowrap">📈 查看</button>' +
      '</div>' +
      '</div>' +
      '</div>';
  });
  return html;
}

async function doSearch(isAuto) {
  if (!currentCode) { if (!isAuto) showToast('请先选择股票', true); return; }
  if (!selectedStart || !selectedEnd) { if (!isAuto) showToast('请选择日期范围（在K线图上点击）', true); return; }
  // 分钟级用原始时间戳比较，日线用日期字符串比较
  if (isIntraday() ? (Number(selectedStart) >= Number(selectedEnd)) : (String(selectedStart) >= String(selectedEnd))) {
    if (!isAuto) showToast('起始日期必须早于结束日期', true); return;
  }
  var searchMode = $('search-mode').value;

  // 纯形态 → 统一走 SSE 流式
  if (searchMode === 'shape') {
    doShapeStream(isAuto);
    return;
  }

  if (_searchRunning) { log('搜索进行中，跳过本次' + (isAuto ? '自动' : '') + '触发'); return; }
  _searchRunning = true;

  // 固化对比快照（此时 currentCode/chartData/selectedStart/selectedEnd 都是查询标的）
  _compareCtx = {
    code: currentCode,
    data: chartData ? chartData.slice() : [],
    start: selectedStart,
    end: selectedEnd,
  };

  if (isAuto) {
    $('refresh-status').textContent = '🔄 刷新中...';
  } else {
    $('overlay').style.display = 'block';
    var label = isIntraday() ? '🔍 分钟级搜索中（拉取数据较慢，请耐心等待）...' : '🔍 搜索中...';
    $('search-results').innerHTML = '<div class="loading">' + label + '</div>';
  }
  var oldCmp = $('compare-div');
  if (oldCmp) oldCmp.remove();

  try {
    const market = $('market-filter').value;
    const searchStart = isIntraday() ? String(selectedStart) : timeToDateStr(selectedStart);
    const searchEnd = isIntraday() ? String(selectedEnd) : timeToDateStr(selectedEnd);
    var searchMode2 = $('search-mode').value;
    const resp = await fetch('/api/search?code=' + escUrl(currentCode) + '&start=' + escUrl(searchStart) + '&end=' + escUrl(searchEnd) + '&top=30&market=' + escUrl(market) + '&period=' + escUrl(currentPeriod) + '&mode=' + escUrl(searchMode2));
    const data = await resp.json();
    $('overlay').style.display = 'none';

    if (!data.results || !data.results.length) {
      $('search-results').innerHTML = '<div class="empty">未找到相似走势</div>';
      return;
    }

    var periodLabel = periodNames[currentPeriod] || currentPeriod;
    var html = '<div style="margin-bottom:12px;color:#999;font-size:12px">' +
      '查询: <b>' + data.query.name + '</b> | ' + data.query.count + '根 | ' +
      periodLabel + ' | ' +
      data.query.direction + ' | 收益率: ' + data.query.total_return + '% | ' +
      '候选池: ' + data.total_candidates + '标的 | ' + data.elapsed + 's</div>';

    if (data.grouped) {
      // A股 / 期货 分组展示，各自独立 Top N
      html += '<div style="font-size:13px;color:#e94560;font-weight:bold;margin:8px 0 6px;border-bottom:1px solid #0f3460;padding-bottom:4px">📈 A股 Top ' + (data.stock_results || []).length + '</div>';
      html += (data.stock_results && data.stock_results.length) ? renderResultItems(data.stock_results)
          : '<div class="empty" style="padding:14px">A股无相似结果</div>';
      html += '<div style="font-size:13px;color:#b8860b;font-weight:bold;margin:14px 0 6px;border-bottom:1px solid #0f3460;padding-bottom:4px">⚖️ 期货 Top ' + (data.future_results || []).length + '</div>';
      html += (data.future_results && data.future_results.length) ? renderResultItems(data.future_results)
          : '<div class="empty" style="padding:14px">期货无相似结果</div>';
    } else {
      html += renderResultItems(data.results);
    }

    $('search-results').innerHTML = html;
    log('Search done: ' + data.results.length + ' results' + (data.grouped ? ' (分组)' : ''));
    if (isAuto) {
      $('refresh-status').textContent = '上次刷新 ' + new Date().toLocaleTimeString('zh-CN', {hour12: false}) +
        ' · ' + currentCode + ' ' + timeToDateStr(selectedStart) + '~' + timeToDateStr(selectedEnd);
    }
  } catch (err) {
    $('overlay').style.display = 'none';
    if (isAuto) {
      $('refresh-status').textContent = '⚠️ 刷新失败: ' + err.message;
    } else {
      showError('搜索失败: ' + err.message);
    }
  } finally {
    _searchRunning = false;
  }
}

// ---- 纯形态匹配 辅助函数 ----

var _autoBoundaryMode = false;

function onSearchModeChange() {
  var mode = $('search-mode').value;
  var shapeSub = $('shape-sub-mode');
  var autoBtn = $('auto-boundary-btn');
  if (mode === 'shape') {
    shapeSub.style.display = 'inline';
    autoBtn.style.display = 'inline';
  } else {
    shapeSub.style.display = 'none';
    autoBtn.style.display = 'none';
    _autoBoundaryMode = false;
    $('btn-auto-boundary').style.background = '#0f3460';
  }
}

function getShapeSubMode() {
  var el = document.querySelector('input[name="shape-sub"]:checked');
  return el ? el.value : 'current';
}

function onShapeSubModeChange() {
  if (getShapeSubMode() === 'history' && $('live-refresh').checked) {
    $('live-refresh').checked = false;
    onLiveRefreshChange();
  }
}

function toggleAutoBoundary() {
  _autoBoundaryMode = !_autoBoundaryMode;
  var btn = $('btn-auto-boundary');
  btn.style.background = _autoBoundaryMode ? '#e94560' : '#0f3460';
  btn.textContent = _autoBoundaryMode ? '🎯 自动边界 (开)' : '🎯 自动边界';
  if (_autoBoundaryMode) {
    resetSelection();
    showToast('🎯 自动边界已开启：点击 K 线图任意位置自动识别形态边界');
  } else {
    showToast('自动边界已关闭');
  }
}

// ---- 流式搜索（统一入口） ----

var _shapeAbortController = null;
var _shapeEventSource = null;
var _shapePaused = false;
var _shapeResults = [];
var _sortMode = 'score';
var _viewedCodes = new Set(); // 已查看过的 code
var _checkedCodes = new Set();// 批量选中

// 从 localStorage 恢复已读状态
try {
  var saved = localStorage.getItem('shape_viewed_codes');
  if (saved) _viewedCodes = new Set(JSON.parse(saved));
} catch(e) {}

function markViewed(code) {
  _viewedCodes.add(code);
  try { localStorage.setItem('shape_viewed_codes', JSON.stringify([..._viewedCodes])); } catch(e) {}
  // 更新对应 DOM 的样式
  var el = document.getElementById('shape-r-' + code.replace(/[^a-zA-Z0-9]/g,'_'));
  if (el) el.classList.add('viewed');
}

function toggleCheck(code, checked) {
  if (checked) _checkedCodes.add(code);
  else _checkedCodes.delete(code);
  updateBatchBar();
}

function updateBatchBar() {
  var bar = $('shape-batch-bar');
  if (!bar) return;
  if (_checkedCodes.size > 0) {
    bar.style.display = 'flex';
    $('batch-count').textContent = _checkedCodes.size;
  } else {
    bar.style.display = 'none';
  }
}

async function batchAddToWatchlist() {
  if (!_checkedCodes.size) return;
  var entries = [];
  _checkedCodes.forEach(function(code) {
    var r = _shapeResults.find(function(x) { return x.code === code; });
    if (r) entries.push({ code: r.code, name: r.name, market: r.type || 'stock' });
  });
  // 弹出分组选择
  var group = await pickGroup();
  var resp = await fetch('/api/watchlist/batch', {
    method: 'POST',
    headers: {'Content-Type': 'application/json'},
    body: JSON.stringify({ codes: entries, group: group })
  });
  var data = await resp.json();
  showToast('✅ 已添加 ' + data.added + ' 只标的到「' + group + '」');
  _checkedCodes.clear();
  updateBatchBar();
  // 取消所有勾选
  document.querySelectorAll('.shape-check').forEach(function(cb) { cb.checked = false; });
  loadWatchlist();
}

async function pickGroup() {
  // 获取分组列表，弹出简易选择
  try {
    var resp = await fetch('/api/watchlist/groups');
    var groups = await resp.json();
  } catch(e) { groups = ['默认分组']; }
  var g = prompt('输入分组名称（或选择已有分组）:\n已有分组: ' + groups.join(', '), '默认分组');
  return g || '默认分组';
}

function doShapeStream(isAuto) {
  if (_shapeEventSource || _shapeAbortController) {
    // 已有搜索在进行中
    showToast('已有搜索在进行中', true);
    return;
  }

  _shapeAbortController = { aborted: false };
  _shapeEventSource = null;
  _shapePaused = false;
  _shapeResults = [];
  _renderedShapeCodes = {};
  _checkedCodes.clear();
  updateBatchBar();

  // 固化对比快照
  _compareCtx = {
    code: currentCode,
    data: chartData ? chartData.slice() : [],
    start: selectedStart,
    end: selectedEnd,
  };

  var oldCmp = $('compare-div');
  if (oldCmp) oldCmp.remove();
  closeCompareView();  // 关闭分屏对比（如果有的话）

  // 初始化结果区
  var subMode = getShapeSubMode();
  var modeLabel = subMode === 'current' ? '当前选股' : '历史回测';
  switchTab('search');  // 确保搜索结果 Tab 可见
  $('search-results').innerHTML =
    '<div class="shape-mode-bar">' +
    '<span>🧬 <b>纯形态-' + modeLabel + '</b></span>' +
    '<span id="shape-stream-status"><span class="sse-dot-pulse"></span> 搜索中... <span id="stream-count">0</span> 条</span>' +
    '<button onclick="pauseShapeSearch()" id="btn-shape-pause" style="background:#b8860b;color:#fff;border:none;padding:3px 10px;border-radius:3px;cursor:pointer;font-size:11px">⏸ 暂停</button>' +
    '<button onclick="stopShapeSearch()" style="background:#e94560;color:#fff;border:none;padding:3px 10px;border-radius:3px;cursor:pointer;font-size:11px">⏹ 终止</button>' +
    '</div>' +
    '<div id="shape-batch-bar" style="display:none;align-items:center;gap:8px;padding:6px 10px;background:#1a2a1a;border-radius:4px;margin-bottom:6px;font-size:12px;color:#26a69a">' +
    '✅ 已选 <b id="batch-count">0</b> 只 | <button onclick="batchAddToWatchlist()" style="background:#26a69a;color:#fff;border:none;padding:3px 10px;border-radius:3px;cursor:pointer;font-size:11px">⭐ 批量加自选</button>' +
    '<button onclick="_checkedCodes.clear();updateBatchBar();var cbs=document.querySelectorAll(\'.shape-check\');cbs.forEach(function(cb){cb.checked=false})" style="background:#333;color:#aaa;border:none;padding:3px 8px;border-radius:3px;cursor:pointer;font-size:11px">取消全选</button>' +
    '</div>' +
    '<div id="shape-results-container"></div>';

  // 直接启动，不用 rAF
  _runShapeStream(isAuto);
}

function _runShapeStream(isAuto) {
  var market = $('market-filter').value;
  var searchStart = isIntraday() ? String(selectedStart) : timeToDateStr(selectedStart);
  var searchEnd = isIntraday() ? String(selectedEnd) : timeToDateStr(selectedEnd);
  var subMode = getShapeSubMode();
  var url = '/api/search-shape-stream?code=' + escUrl(currentCode) +
    '&start=' + escUrl(searchStart) + '&end=' + escUrl(searchEnd) +
    '&market=' + escUrl(market) + '&period=' + escUrl(currentPeriod) +
    '&sub_mode=' + escUrl(subMode);

  // 使用浏览器原生 EventSource —— 不在 JS 主线程阻塞
  var es = new EventSource(url);
  _shapeEventSource = es;

  es.onmessage = function(event) {
    if (_shapePaused) return;
    try {
      var data = JSON.parse(event.data);
      if (data.start) {
        $('shape-stream-status').innerHTML = '<span class="sse-dot-pulse"></span> 已连接，正在搜索...';
        return;
      }
      if (data.error) { showError('搜索出错: ' + data.error); es.close(); return; }
      if (data.batch) {
        // 累积所有批次结果（按 code 去重，保留最新）
        data.batch.forEach(function(r) {
          var existing = -1;
          for (var i = 0; i < _shapeResults.length; i++) {
            if (_shapeResults[i].code === r.code) { existing = i; break; }
          }
          if (existing >= 0) _shapeResults[existing] = r;
          else _shapeResults.push(r);
        });
        incrementallyRenderResults(_shapeResults, subMode);
        if (data.elapsed !== undefined) {
          $('shape-stream-status').innerHTML = '<span class="sse-dot-pulse"></span> 已找到 <b id=\"stream-count\">' + _shapeResults.length + '</b> 条 (耗时 ' + data.elapsed + 's)';
        }
      }
      if (data.done) {
        $('shape-stream-status').innerHTML = '✅ 完成 | <b>' + _shapeResults.length + '</b> 条结果 (总耗时 ' + (data.elapsed||'?') + 's)';
        $('btn-shape-pause').style.display = 'none';
        es.close();
        cleanupShapeSearch();
        // 流式完成后按当前排序模式重排
        rerenderSortedResults();
      }
    } catch(e) {}
  };

  es.onerror = function(err) {
    // CLOSED 且还没有收到任何结果 → 连接失败，清理
    if (es.readyState === EventSource.CLOSED) {
      if (_shapeResults.length === 0 && _shapeAbortController && !_shapeAbortController.aborted) {
        // 连接失败但非用户主动终止
        showError('搜索连接中断，请重试');
        cleanupShapeSearch();
      } else if (_shapeResults.length > 0) {
        // 已有结果后连接断开 → 服务器端可能已完成或出错，优雅结束
        cleanupShapeSearch();
      }
      // 没有结果且 _shapeAbortController 为 null → 已手动终止，忽略
    }
    // CONNECTING → EventSource 正在重连，不做任何事
  };
}

function cleanupShapeSearch() {
  if (_shapeEventSource) { _shapeEventSource.close(); _shapeEventSource = null; }
  _shapeAbortController = null;
  _shapePaused = false;
  var statusEl = $('shape-stream-status');
  if (statusEl && _shapeResults.length > 0) {
    statusEl.innerHTML = '✅ 已完成 | <b>' + _shapeResults.length + '</b> 条结果';
  }
  var pauseBtn = $('btn-shape-pause');
  if (pauseBtn) pauseBtn.style.display = 'none';
}

function pauseShapeSearch() {
  if (_shapePaused) {
    _shapePaused = false;
    $('btn-shape-pause').textContent = '⏸ 暂停';
    $('btn-shape-pause').style.background = '#b8860b';
    $('shape-stream-status').innerHTML = '<span class="sse-dot-pulse"></span> 搜索中... <span id="stream-count">' + _shapeResults.length + '</span> 条';
  } else {
    _shapePaused = true;
    $('btn-shape-pause').textContent = '▶ 继续';
    $('btn-shape-pause').style.background = '#26a69a';
    $('shape-stream-status').textContent = '⏸ 已暂停 | ' + _shapeResults.length + ' 条结果';
  }
}

function stopShapeSearch() {
  if (_shapeEventSource) { _shapeEventSource.close(); _shapeEventSource = null; }
  if (_shapeAbortController) { _shapeAbortController.aborted = true; _shapeAbortController = null; }
  _shapePaused = false;
  var statusEl = $('shape-stream-status');
  if (statusEl) statusEl.innerHTML = '⏹ 已终止 | <b>' + _shapeResults.length + '</b> 条结果';
  var pauseBtn = $('btn-shape-pause');
  if (pauseBtn) pauseBtn.style.display = 'none';
}

// ---- 增量 DOM 渲染 ----

var _renderedShapeCodes = {}; // code → true (just tracking, not storing DOM refs)

function incrementallyRenderResults(results, subMode) {
  var container = $('shape-results-container');
  if (!container) return;

  // 只追加新结果
  var toAdd = [];
  results.forEach(function(r) {
    if (!_renderedShapeCodes[r.code]) {
      _renderedShapeCodes[r.code] = true;
      toAdd.push(r);
    }
  });

  if (toAdd.length === 0) return;

  // 按当前排序模式排列新元素
  toAdd.sort(function(a, b) { return _getSortValue(b) - _getSortValue(a); });

  // 创建并插入（保持排序降序）
  toAdd.forEach(function(r) {
    var el = createShapeResultElement(r, subMode);
    var rVal = _getSortValue(r);
    var inserted = false;
    var children = container.children;
    for (var i = 0; i < children.length; i++) {
      var existingVal = _getElSortValue(children[i]);
      if (rVal > existingVal) {
        container.insertBefore(el, children[i]);
        inserted = true;
        break;
      }
    }
    if (!inserted) container.appendChild(el);
  });
}

// 从结果对象获取当前排序值
function _getSortValue(r) {
  if (_sortMode === 'contour') return r.contour_score || 0;
  if (_sortMode === 'skeleton') return r.skeleton_score || 0;
  if (_sortMode === 'dtw') return r.dtw_score || 0;
  return r.score || 0;
}

// 从 DOM 元素获取当前排序值
function _getElSortValue(el) {
  if (_sortMode === 'contour') return parseFloat(el.getAttribute('data-contour')) || 0;
  if (_sortMode === 'skeleton') return parseFloat(el.getAttribute('data-skeleton')) || 0;
  if (_sortMode === 'dtw') return parseFloat(el.getAttribute('data-dtw')) || 0;
  return parseFloat(el.getAttribute('data-sort-value')) || 0;
}

// 排序切换：全量重排
function onSortModeChange(sortVal) {
  if (sortVal) {
    _sortMode = sortVal;
    $('sort-mode').value = sortVal;
    // 更新排序条 UI
    document.querySelectorAll('.sort-opt').forEach(function(o){
      o.classList.toggle('active', o.getAttribute('data-sort') === sortVal);
    });
  } else {
    _sortMode = $('sort-mode').value;
  }
  if (_shapeResults.length > 0) {
    rerenderSortedResults();
  }
}

function rerenderSortedResults() {
  var container = $('shape-results-container');
  if (!container) return;

  // 按当前排序模式排列全部结果
  _shapeResults.sort(function(a, b) { return _getSortValue(b) - _getSortValue(a); });

  // 清除并重建
  container.innerHTML = '';
  _renderedShapeCodes = {};

  // 批量创建，一次性插入
  var subMode = getShapeSubMode();
  var fragment = document.createDocumentFragment();
  _shapeResults.forEach(function(r) {
    _renderedShapeCodes[r.code] = true;
    var el = createShapeResultElement(r, subMode);
    fragment.appendChild(el);
  });
  container.appendChild(fragment);

  // 恢复复选框状态
  _checkedCodes.forEach(function(code) {
    var el = document.getElementById('shape-r-' + code.replace(/[^a-zA-Z0-9]/g, '_'));
    if (el) {
      var cb = el.querySelector('.shape-check');
      if (cb) cb.checked = true;
    }
  });
}

function createShapeResultElement(r, subMode) {
  var elId = 'shape-r-' + r.code.replace(/[^a-zA-Z0-9]/g, '_');
  var sortVal = r.score || 0;
  var div = document.createElement('div');
  div.id = elId;
  div.className = 'result-item shape-result-item';
  div.setAttribute('data-sort-value', sortVal);
  div.setAttribute('data-code', r.code);
  div.setAttribute('data-contour', r.contour_score || 0);
  div.setAttribute('data-skeleton', r.skeleton_score || 0);
  div.setAttribute('data-dtw', r.dtw_score || 0);
  div.style.position = 'relative';
  div.style.zIndex = '1';
  div.style.pointerEvents = 'auto';
  if (_viewedCodes.has(r.code)) div.classList.add('viewed');

  var ms = String(r.match_start || '').replace('T', ' ');
  var me = String(r.match_end || '').replace('T', ' ');
  var scoreColor = r.score >= 80 ? '#c084fc' : (r.score >= 60 ? '#e94560' : '#999');
  var typeTagStr = r.type === 'future' ? ' <span style="background:#b8860b;color:#fff;font-size:10px;padding:1px 5px;border-radius:3px;margin-left:4px">期货</span>' : '';
  var daysLabel = r.match_days ? ' (' + r.match_days + '根)' : '';

  var breakdownHtml = '';
  if (r.contour_score !== undefined) {
    breakdownHtml = '<div class="score-breakdown">' +
      '<span class="sb-shape">轮廓 ' + (r.contour_score||0) + '%</span>' +
      '<span class="sb-skel">骨架 ' + (r.skeleton_score||0) + '%</span>' +
      '<span class="sb-dtw">纹理 ' + (r.dtw_score||0) + '%</span>' +
      '</div>';
  }

  var futureHtml = '';
  if (subMode === 'history' && r.future_30d !== undefined) {
    var cls30 = (r.future_30d||0) >= 0 ? 'color:#e94560' : 'color:#26a69a';
    var cls60 = (r.future_60d||0) >= 0 ? 'color:#e94560' : 'color:#26a69a';
    var cls90 = (r.future_90d||0) >= 0 ? 'color:#e94560' : 'color:#26a69a';
    futureHtml = '<div class="future-return">📊 后续: ' +
      '<span style="' + cls30 + '">30日 ' + (r.future_30d > 0 ? '+' : '') + (r.future_30d !== null ? r.future_30d + '%' : '-') + '</span> | ' +
      '<span style="' + cls60 + '">60日 ' + (r.future_60d > 0 ? '+' : '') + (r.future_60d !== null ? r.future_60d + '%' : '-') + '</span> | ' +
      '<span style="' + cls90 + '">90日 ' + (r.future_90d > 0 ? '+' : '') + (r.future_90d !== null ? r.future_90d + '%' : '-') + '</span>' +
      '</div>';
  }

  var code = r.code;
  var type = r.type || 'stock';

  div.innerHTML =
    '<div style="display:flex;justify-content:space-between;align-items:flex-start">' +
    '<input type="checkbox" class="shape-check" style="margin-top:14px;margin-right:8px;flex-shrink:0;accent-color:#e94560" title="勾选后批量加自选">' +
    '<div class="shape-result-body" style="flex:1;cursor:pointer;pointer-events:auto">' +
    '<div class="result-header"><span class="result-score" style="color:' + scoreColor + '">' + r.score + '%</span>' +
    '<span class="result-name">' + escHtml(r.code) + ' ' + escHtml(r.name||'') + typeTagStr + daysLabel + '</span></div>' +
    '<div class="result-dates">' + ms + ' ~ ' + me + '</div>' +
    breakdownHtml + futureHtml +
    '<div class="result-bar"><div class="result-bar-fill" style="width:' + r.score + '%"></div></div>' +
    '</div>' +
    '<button class="shape-view-btn" style="background:#0f3460;color:#4fc3f7;border:1px solid #1a5080;padding:4px 8px;border-radius:3px;cursor:pointer;font-size:11px;margin-left:8px;white-space:nowrap;margin-top:10px;pointer-events:auto">📈 查看</button>' +
    '</div>';

  // 用 addEventListener 绑定事件，比 inline onclick 可靠
  var checkbox = div.querySelector('.shape-check');
  checkbox.addEventListener('click', function(e) {
    e.stopPropagation();
    toggleCheck(code, checkbox.checked);
  });

  var md = r.match_days || 0;
  var si = r.start_idx;  // 历史回测匹配段起始索引
  var ei = r.end_idx;    // 历史回测匹配段结束索引
  var body = div.querySelector('.shape-result-body');
  body.addEventListener('click', function(e) {
    markViewed(code);
    quickViewResult(code, type, md, si, ei);
  });

  var btn = div.querySelector('.shape-view-btn');
  btn.addEventListener('click', function(e) {
    e.stopPropagation();
    markViewed(code);
    quickViewResult(code, type, md, si, ei);
  });

  return div;
}

async function detectAutoBoundary(clickTime) {
  try {
    var resp = await fetch('/api/auto-boundary?code=' + escUrl(currentCode) + '&click_date=' + escUrl(String(clickTime)) + '&period=' + escUrl(currentPeriod));
    var data = await resp.json();
    if (data.start_date && data.end_date) {
      selectedStart = data.start_date;
      selectedEnd = data.end_date;
      $('date-start').value = isIntraday() ? String(selectedStart).slice(0,10) : selectedStart;
      $('date-end').value = isIntraday() ? String(selectedEnd).slice(0,10) : selectedEnd;
      refreshMarkers();
      refreshHighlight();
      var bars = data.bars || countSelectedBars();
      $('hint').innerHTML = '🎯 自动识别边界: <b>' + bars + ' 根</b>K线 (' + data.start_date + ' ~ ' + data.end_date + ')';
      $('hint').className = 'hint done';
      showToast('🎯 已自动识别形态边界: ' + bars + ' 根K线');
    }
  } catch(e) {
    showToast('边界识别失败: ' + e.message, true);
  }
}

// ---- 实时刷新 ----
var _liveTimer = null;

function onLiveRefreshChange() {
  var enabled = $('live-refresh').checked;
  if (_liveTimer) { clearInterval(_liveTimer); _liveTimer = null; }
  if (enabled) {
    var sec = parseInt($('refresh-interval').value) || 300;
    _liveTimer = setInterval(function() { doSearch(true); }, sec * 1000);
    var segDesc = currentCode ?
      (currentCode + ' ' + timeToDateStr(selectedStart) + ' ~ ' + timeToDateStr(selectedEnd)) : '当前选段';
    $('refresh-status').textContent = '按 ' + segDesc + ' 每' + Math.round(sec / 60) + '分钟刷新';
    showToast('🔄 实时刷新已开启: ' + segDesc);
  } else {
    $('refresh-status').textContent = '';
    showToast('实时刷新已关闭');
  }
}

// ---- 对比 ----
var compareChart = null;

async function showCompare(ev, code, start, end, score, name, corr, type) {
  var items = document.querySelectorAll('.result-item');
  items.forEach(function(el) { el.classList.remove('selected'); });
  if (ev && ev.currentTarget) ev.currentTarget.classList.add('selected');
  var marketLabel = (type === 'future') ? ' [期货]' : '';

  try {
    var marketParam = '&market=' + escUrl(type || 'stock') + '&period=' + escUrl(currentPeriod);
    var resp1 = await fetch('/api/compare?code=' + escUrl(code) + '&start=' + escUrl(start) + '&end=' + escUrl(end) + marketParam);
    var data = await resp1.json();

    var cmpStart = isIntraday() ? String(selectedStart) : selectedStart;
    var cmpEnd = isIntraday() ? String(selectedEnd) : selectedEnd;
    var cmpUrl = '/api/compare?code=' + escUrl(currentCode) + '&start=' + escUrl(cmpStart) + '&end=' + escUrl(cmpEnd) + '&market=stock&period=' + escUrl(currentPeriod);
    var resp2 = await fetch(cmpUrl);
    var qdata = await resp2.json();

    var div = $('compare-div');
    if (!div) {
      div = document.createElement('div');
      div.id = 'compare-div';
      div.className = 'compare-view';
      $('search-results').appendChild(div);
    }

    div.innerHTML = '<h3>📊 ' + code + ' ' + name + marketLabel + ' — 相似度 ' + score + '% | 皮尔逊 r=' + corr + '</h3>' +
      '<div style="display:flex;gap:8px">' +
      '<div style="flex:1"><div style="font-size:11px;color:#e94560;margin-bottom:4px">查询段: ' + qdata.dates[0] + ' ~ ' + qdata.dates[qdata.dates.length-1] + '</div><div id="compare-query-chart" style="height:180px"></div></div>' +
      '<div style="flex:1"><div style="font-size:11px;color:#4fc3f7;margin-bottom:4px">匹配段: ' + data.dates[0] + ' ~ ' + data.dates[data.dates.length-1] + '</div><div id="compare-match-chart" style="height:180px"></div></div>' +
      '</div>' +
      '<div style="font-size:11px;color:#999;margin-top:8px">📐 归一化叠加对比（红线=查询段，蓝线=匹配段）</div>' +
      '<div id="compare-overlay-chart" style="height:200px;margin-top:4px"></div>';

    div.scrollIntoView({ behavior: 'smooth' });

    setTimeout(function() {
      // Mini K-line charts
      drawMiniChart('compare-query-chart', qdata.candles || [], '#e94560', '#26a69a');
      drawMiniChart('compare-match-chart', data.candles || [], '#e94560', '#26a69a');

      // Normalized overlay
      var overlayCtn = $('compare-overlay-chart');
      if (!overlayCtn) return;
      overlayCtn.innerHTML = '';

      var overlay = createChart(overlayCtn, {
        layout: { background: { color: '#13132b' }, textColor: '#999' },
        grid: { vertLines: { color: '#1a1a3e' }, horzLines: { color: '#1a1a3e' } },
        rightPriceScale: { borderColor: '#2a2a4e' },
        timeScale: { borderColor: '#2a2a4e', visible: false },
        width: overlayCtn.clientWidth,
        height: 200,
      });

      function toPct(arr) {
        return arr.map(function(v, i) {
          return { time: i / Math.max(1, arr.length - 1), value: arr[i] };
        });
      }

      var qLine = overlay.addLineSeries({ color: '#e94560', lineWidth: 2, lastValueVisible: true, priceFormat: { type: 'custom', formatter: function(v) { return v.toFixed(2); } } });
      qLine.setData(toPct(qdata.norm));

      var mLine = overlay.addLineSeries({ color: '#4fc3f7', lineWidth: 2, lastValueVisible: true, priceFormat: { type: 'custom', formatter: function(v) { return v.toFixed(2); } } });
      mLine.setData(toPct(data.norm));

      overlay.timeScale().fitContent();
    }, 200);
  } catch (err) {
    log('showCompare error: ' + err.message);
  }
}

function drawMiniChart(containerId, candles, upColor, downColor) {
  var ctn = document.getElementById(containerId);
  console.log('[drawMiniChart]', containerId, 'ctn:', !!ctn, 'candles:', candles?.length, 'w:', ctn?.clientWidth);
  if (!ctn) { console.warn('[drawMiniChart] container not found:', containerId); return; }
  if (!candles || !candles.length) { console.warn('[drawMiniChart] no candles'); return; }
  ctn.innerHTML = '';

  var _cc = (typeof createChart !== 'undefined') ? createChart : LightweightCharts.createChart;
  try {
    var mc = _cc(ctn, {
      layout: { background: { color: '#0d0d1f' }, textColor: '#888' },
      grid: { vertLines: { visible: false }, horzLines: { visible: false } },
      rightPriceScale: { borderVisible: false, visible: false },
      timeScale: { borderVisible: false, visible: false },
      crosshair: { mode: 0 },
      width: ctn.clientWidth || 280,
      height: 160,
      handleScroll: { vertTouchDrag: false, horzTouchDrag: false },
      handleScale: { vertTouchDrag: false, horzTouchDrag: false },
    });

    var cs = mc.addCandlestickSeries({
      upColor: upColor, downColor: downColor,
      borderUpColor: upColor, borderDownColor: downColor,
      wickUpColor: upColor, wickDownColor: downColor,
    });
    cs.setData(candles);
    mc.timeScale().fitContent();
    console.log('[drawMiniChart]', containerId, 'OK');
  } catch(e) {
    console.error('[drawMiniChart]', containerId, 'ERROR:', e.message);
    ctn.innerHTML = '<span style="color:red;font-size:11px">图表加载失败</span>';
  }
}

// ---- MACD 副图 ----
let macdChart = null;
let macdDifSeries = null;
let macdDeaSeries = null;
let macdHistSeries = null;

function calcEMA(data, period) {
  const k = 2 / (period + 1);
  const ema = [data[0]];
  for (let i = 1; i < data.length; i++) {
    ema.push(data[i] * k + ema[i - 1] * (1 - k));
  }
  return ema;
}

function calcMACD(data, fast, slow, signal) {
  fast = fast || 12; slow = slow || 26; signal = signal || 9;
  const closes = data.map(function(d) { return d.close; });
  const emaFast = calcEMA(closes, fast);
  const emaSlow = calcEMA(closes, slow);
  const dif = emaFast.map(function(v, i) { return v - emaSlow[i]; });
  const dea = calcEMA(dif, signal);
  const histogram = dif.map(function(v, i) { return (v - dea[i]) * 2; });
  return { dif: dif, dea: dea, histogram: histogram };
}

function createMACDChart() {
  const el = $('macd-chart');
  if (!el) {
    setTimeout(createMACDChart, 300);
    return;
  }

  if (typeof LightweightCharts === 'undefined' && typeof createChart === 'undefined') {
    setTimeout(createMACDChart, 500);
    return;
  }
  const cc = (typeof createChart !== 'undefined') ? createChart : LightweightCharts.createChart;

  // 容器尺寸为0时使用 fallback，后续 resize 事件会更新为真实尺寸
  var mw = el.clientWidth || 800;
  var mh = el.clientHeight || 130;

  macdChart = cc(el, {
    layout: { background: { color: '#13132b' }, textColor: '#888' },
    grid: { vertLines: { color: '#1a1a3e' }, horzLines: { color: '#1a1a3e' } },
    crosshair: { mode: 1 },
    rightPriceScale: { borderColor: '#2a2a4e', scaleMargins: { top: 0.1, bottom: 0.1 }, minimumWidth: 72 },
    timeScale: { borderColor: '#2a2a4e', timeVisible: false },
    handleScroll: { vertTouchDrag: false, horzTouchDrag: false, mouseWheel: false, pressedMouseMove: false },
    handleScale: { axisPressedMouseMove: false, mouseWheel: false, pinch: false },
    width: mw,
    height: mh,
  });

  macdHistSeries = macdChart.addHistogramSeries({
    color: '#26a69a',
    priceFormat: { type: 'custom', formatter: function(v) { return v.toFixed(4); } },
  });

  macdDifSeries = macdChart.addLineSeries({
    color: '#e94560', lineWidth: 1,
    priceFormat: { type: 'custom', formatter: function(v) { return v.toFixed(4); } },
  });

  macdDeaSeries = macdChart.addLineSeries({
    color: '#4fc3f7', lineWidth: 1,
    priceFormat: { type: 'custom', formatter: function(v) { return v.toFixed(4); } },
  });

  // ResizeObserver 自动适配容器尺寸
  if (window.ResizeObserver) {
    new ResizeObserver(function() { resizeCharts(); }).observe(el);
  }

  log('MACD chart created');
}

function updateMACD(data) {
  if (!macdChart) createMACDChart();
  if (!macdHistSeries || !macdDifSeries || !macdDeaSeries) {
    setTimeout(function() { updateMACD(data); }, 200);
    return;
  }

  const macd = calcMACD(data);
  const histData = [];
  const difData = [];
  const deaData = [];

  for (let i = 0; i < data.length; i++) {
    const t = data[i].time;
    const h = macd.histogram[i];
    histData.push({
      time: t,
      value: macd.histogram[i],
      color: h >= 0 ? 'rgba(38,166,154,0.7)' : 'rgba(233,69,96,0.7)',
    });
    if (isFinite(macd.dif[i])) difData.push({ time: t, value: macd.dif[i] });
    if (isFinite(macd.dea[i])) deaData.push({ time: t, value: macd.dea[i] });
  }

  macdHistSeries.setData(histData);
  macdDifSeries.setData(difData);
  macdDeaSeries.setData(deaData);

  // 使用逻辑范围同步（基于数据索引，不依赖时间字符串解析）
  requestAnimationFrame(function() {
    requestAnimationFrame(function() {
      if (chart && macdChart) {
        var range = chart.timeScale().getVisibleLogicalRange();
        if (range) {
          macdChart.timeScale().setVisibleLogicalRange(range);
        }
      }
    });
  });
}

var _syncing = false;
function syncMACDTimeScale() {
  if (_syncing || !chart || !macdChart) return;
  try {
    var range = chart.timeScale().getVisibleLogicalRange();
    if (range) {
      _syncing = true;
      macdChart.timeScale().setVisibleLogicalRange(range);
      _syncing = false;
    }
  } catch(e) { _syncing = false; }
}

// ---- Tab 切换 ----
function switchTab(tab) {
  document.querySelectorAll('.tab-btn').forEach(function(b) { b.classList.remove('active'); });
  document.querySelectorAll('.tab-content').forEach(function(c) { c.classList.remove('active'); });

  if (tab === 'search') {
    document.querySelector('.tab-btn:nth-child(1)').classList.add('active');
    $('tab-search').classList.add('active');
  } else if (tab === 'saved') {
    document.querySelector('.tab-btn:nth-child(2)').classList.add('active');
    $('tab-saved').classList.add('active');
    loadSavedSegments();
  } else if (tab === 'watchlist') {
    document.querySelector('.tab-btn:nth-child(3)').classList.add('active');
    $('tab-watchlist').classList.add('active');
    loadWatchlist();
  } else if (tab === 'alerts') {
    document.querySelector('.tab-btn:nth-child(4)').classList.add('active');
    $('tab-alerts').classList.add('active');
    loadAlerts();
  }
}

// ---- 自选列表 ----
var _watchlistCache = [];
var _watchlistGroupFilter = '全部';

async function loadWatchlist() {
  try {
    var resp = await fetch('/api/watchlist');
    _watchlistCache = await resp.json();
    var container = $('watchlist-list');
    var badge = $('watchlist-badge');

    if (_watchlistCache.length > 0) {
      badge.textContent = _watchlistCache.length;
      badge.style.display = 'inline-block';
    } else {
      badge.style.display = 'none';
    }

    if (!_watchlistCache.length) {
      container.innerHTML = '<div class="saved-empty"><div class="icon">⭐</div>暂无自选标的<br><span style="font-size:12px;color:#444">加载股票后点击「⭐ 加自选」</span></div>';
      return;
    }

    // 收集所有分组（含当前选中的分组，即使还没有标的）
    var groups = [];
    var groupSet = {};
    _watchlistCache.forEach(function(item) {
      var g = item.group || '默认分组';
      if (!groupSet[g]) { groupSet[g] = true; groups.push(g); }
    });
    // 确保当前选中的分组在列表中
    var curFilter = _watchlistGroupFilter || '全部';
    if (curFilter !== '全部' && !groupSet[curFilter]) {
      groupSet[curFilter] = true; groups.push(curFilter);
    }

    var currentGroup = _watchlistGroupFilter || '全部';
    var html = '<div style="display:flex;gap:6px;align-items:center;margin-bottom:8px;flex-wrap:wrap">' +
      '<span style="font-size:11px;color:#888">分组:</span>' +
      '<select id="wl-group-filter" onchange="_watchlistGroupFilter=this.value;loadWatchlist()" style="background:#1a1a2e;border:1px solid #0f3460;color:#e0e0e0;padding:3px 6px;border-radius:3px;font-size:11px">' +
      '<option value="全部"' + (currentGroup === '全部' ? ' selected' : '') + '>全部 (' + _watchlistCache.length + ')</option>';
    groups.forEach(function(g) {
      var count = _watchlistCache.filter(function(i) { return (i.group||'默认分组') === g; }).length;
      html += '<option value="' + escHtml(g) + '"' + (currentGroup === g ? ' selected' : '') + '>' + escHtml(g) + ' (' + count + ')</option>';
    });
    html += '</select>' +
      '<button onclick="createWatchlistGroup()" style="background:#1a3e2a;color:#4ade80;border:1px solid #2a5e3a;padding:3px 8px;border-radius:3px;cursor:pointer;font-size:11px">➕ 新建分组</button>' +
      '</div>';

    _watchlistCache.forEach(function(item) {
      var itemGroup = item.group || '默认分组';
      if (currentGroup !== '全部' && itemGroup !== currentGroup) return;
      var groupTag = ' <span style="background:#333;color:#999;font-size:10px;padding:1px 5px;border-radius:3px;margin-left:4px">' + escHtml(itemGroup) + '</span>';
      var typeTag = item.market === 'future' ? ' <span style=\"background:#b8860b;color:#fff;font-size:10px;padding:1px 5px;border-radius:3px\">期货</span>' : '';
      var addedDate = String(item.added_at || '').slice(0, 10);
      var itemPeriod = item.period || 'daily';
      var pLabel = periodNames[itemPeriod] || itemPeriod;
      var noteText = escHtml(item.note || '');
      var noteId = 'wl-note-' + escHtml(item.code).replace(/[^a-zA-Z0-9]/g,'');
      html += '<div class="saved-item" onclick="viewStock(\'' + escHtml(item.code) + '\',\'' + (item.market||'stock') + '\')">' +
        '<div style="font-size:14px;color:#e0e0e0;font-weight:bold;margin-bottom:4px">' + escHtml(item.code) + ' ' + escHtml(item.name) + typeTag + groupTag +
        ' <span style="font-size:10px;color:#666;font-weight:normal;margin-left:4px">[' + pLabel + ']</span>' +
        '</div>' +
        '<div style="font-size:11px;color:#888;margin-bottom:2px">📅 ' + addedDate + ' 加入自选' +
        ' | <span id="' + noteId + '-display">' + (noteText ? '📝 ' + noteText : '<span style="color:#555">无备注</span>') + '</span>' +
        '</div>' +
        // 内联编辑区（默认隐藏）
        '<div id="' + noteId + '-edit" style="display:none;margin-top:4px" onclick="event.stopPropagation()">' +
        '<input id="' + noteId + '-input" type="text" value="' + noteText + '" placeholder="输入备注..." style="width:100%;background:#1a1a2e;border:1px solid #0f3460;color:#e0e0e0;padding:4px 8px;border-radius:3px;font-size:12px;margin-bottom:4px">' +
        '<button onclick="saveWatchlistNote(\'' + escHtml(item.code) + '\')" style="background:#26a69a;color:#fff;border:none;padding:2px 8px;border-radius:3px;cursor:pointer;font-size:11px;margin-right:4px">💾 保存</button>' +
        '<button onclick="cancelEditNote(\'' + escHtml(item.code) + '\')" style="background:#333;color:#aaa;border:none;padding:2px 8px;border-radius:3px;cursor:pointer;font-size:11px">取消</button>' +
        '</div>' +
        '<div class="saved-actions">' +
        '<button onclick="event.stopPropagation();event.preventDefault();viewStock(\'' + escHtml(item.code) + '\',\'' + (item.market||'stock') + '\')">📈 查看</button>' +
        '<button onclick="event.stopPropagation();event.preventDefault();changeWatchlistGroup(\'' + escHtml(item.code) + '\')">📁 分组</button>' +
        '<button onclick="event.stopPropagation();event.preventDefault();editWatchlistNote(\'' + escHtml(item.code) + '\')">✏️ 备注</button>' +
        '<button class="danger" onclick="event.stopPropagation();event.preventDefault();removeFromWatchlist(\'' + escHtml(item.code) + '\')">✕ 移除</button>' +
        '</div>' +
        '</div>';
    });
    container.innerHTML = html;
    updateWatchlistBtn();
    log('Watchlist loaded: ' + _watchlistCache.length);
  } catch(e) { log('loadWatchlist error: ' + e.message); }
}

async function toggleWatchlist() {
  if (!currentCode) { showToast('请先加载股票', true); return; }
  // 检查是否已在自选
  var exists = _watchlistCache.some(function(i) { return i.code === currentCode; });
  if (exists) {
    await removeFromWatchlist(currentCode);
  } else {
    await addToWatchlist();
  }
}

async function addToWatchlist() {
  try {
    var name = $('stock-input').value.replace(currentCode, '').trim() || currentCode;
    var market = 'stock';
    // 简单判断期货（代码含字母）
    if (/[A-Za-z]/.test(currentCode)) market = 'future';
    var group = await pickGroup();
    var resp = await fetch('/api/watchlist', {
      method: 'POST',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({ code: currentCode, name: name, market: market, period: currentPeriod, group: group })
    });
    var data = await resp.json();
    if (data.ok) {
      var today = new Date().toISOString().slice(0, 10);
      showToast('⭐ 已加入自选 (' + today + ')');
      loadWatchlist();
    }
  } catch(e) {
    showToast('添加失败', true);
  }
}

async function removeFromWatchlist(code) {
  await fetch('/api/watchlist/' + escUrl(code), { method: 'DELETE' });
  showToast('已移除自选');
  loadWatchlist();
}

function editWatchlistNote(code) {
  var noteId = 'wl-note-' + code.replace(/[^a-zA-Z0-9]/g,'');
  var display = $(noteId + '-display');
  var edit = $(noteId + '-edit');
  var input = $(noteId + '-input');
  if (display) display.style.display = 'none';
  if (edit) edit.style.display = 'block';
  if (input) { input.focus(); input.select(); }
}

function cancelEditNote(code) {
  var noteId = 'wl-note-' + code.replace(/[^a-zA-Z0-9]/g,'');
  var display = $(noteId + '-display');
  var edit = $(noteId + '-edit');
  if (display) display.style.display = 'inline';
  if (edit) edit.style.display = 'none';
}

async function saveWatchlistNote(code) {
  var noteId = 'wl-note-' + code.replace(/[^a-zA-Z0-9]/g,'');
  var input = $(noteId + '-input');
  var note = input ? input.value.trim() : '';
  try {
    var resp = await fetch('/api/watchlist/' + escUrl(code), {
      method: 'PUT',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({ note: note })
    });
    var data = await resp.json();
    if (data.ok) {
      showToast('✅ 备注已保存');
      loadWatchlist();
    } else {
      showToast('保存失败', true);
    }
  } catch(e) {
    showToast('保存失败: ' + e.message, true);
  }
}

function createWatchlistGroup() {
  // 找到分组选择器后面的 DOM 位置，显示内联输入框
  var filterEl = document.getElementById('wl-group-filter');
  if (!filterEl) return;
  // 移除已有输入框
  var old = document.getElementById('wl-new-group-input');
  if (old) { old.remove(); return; }
  var input = document.createElement('input');
  input.id = 'wl-new-group-input';
  input.type = 'text';
  input.placeholder = '输入新分组名称，回车确认';
  input.style.cssText = 'background:#1a1a2e;border:1px solid #4fc3f7;color:#e0e0e0;padding:3px 8px;border-radius:3px;font-size:11px;width:140px;margin-left:4px';
  input.onkeydown = function(e) {
    if (e.key === 'Enter') {
      var name = input.value.trim();
      input.remove();
      if (!name) return;
      var groups = new Set();
      _watchlistCache.forEach(function(i) { groups.add(i.group || '默认分组'); });
      if (groups.has(name)) { showToast('分组「' + name + '」已存在', true); return; }
      _watchlistGroupFilter = name;
      showToast('✅ 分组「' + name + '」已创建，添加标的后即可使用');
      loadWatchlist();
    } else if (e.key === 'Escape') {
      input.remove();
    }
  };
  input.onblur = function() { setTimeout(function() { if (input.parentNode) input.remove(); }, 200); };
  filterEl.parentNode.insertBefore(input, filterEl.nextSibling);
  setTimeout(function() { input.focus(); }, 50);
}

async function changeWatchlistGroup(code) {
  var groups = [];
  _watchlistCache.forEach(function(i) { var g = i.group || '默认分组'; if (groups.indexOf(g) < 0) groups.push(g); });
  var newGroup = prompt('更改分组（输入新名称可创建新分组）:\n当前分组: ' + groups.join(', '), '默认分组');
  if (!newGroup || !newGroup.trim()) return;
  newGroup = newGroup.trim();
  var resp = await fetch('/api/watchlist/' + escUrl(code), {
    method: 'PUT',
    headers: {'Content-Type': 'application/json'},
    body: JSON.stringify({ group: newGroup })
  });
  if ((await resp.json()).ok) {
    showToast('✅ 已移至「' + newGroup + '」');
    loadWatchlist();
  }
}

function updateWatchlistBtn() {
  var btn = $('watchlist-btn');
  if (!currentCode) return;
  var exists = _watchlistCache.some(function(i) { return i.code === currentCode; });
  if (exists) {
    btn.innerHTML = '✅ 已自选';
    btn.style.color = '#26a69a';
  } else {
    btn.innerHTML = '⭐ 加自选';
    btn.style.color = '#f0c040';
  }
}

// ---- 保存/加载片段 ----
// ---- Toast 通知 ----
var toastTimer = null;
function showToast(msg, isError) {
  var t = $('toast');
  t.textContent = msg;
  t.className = 'toast ' + (isError ? 'error' : '') + ' show';
  if (toastTimer) clearTimeout(toastTimer);
  toastTimer = setTimeout(function() { t.classList.remove('show'); }, 2500);
}

// ---- 内联保存对话框 ----
function showSaveDialog() {
  if (!currentCode || !selectedStart || !selectedEnd) {
    showToast('请先在K线图上选择起点和终点', true);
    return;
  }
  // 移除旧对话框
  var old = document.querySelector('.save-dialog-overlay');
  if (old) old.remove();

  var days = countDays(selectedStart, selectedEnd);
  var dlg = document.createElement('div');
  dlg.className = 'save-dialog-overlay';
  dlg.innerHTML = '<div class="save-dialog">' +
    '<h3>💾 保存走势片段</h3>' +
    '<div class="save-dialog-info">' + currentCode + ' | ' + timeToDateStr(selectedStart) + ' ~ ' + timeToDateStr(selectedEnd) + ' (' + days + '天) | ' + periodNames[currentPeriod] + '</div>' +
    '<input type="text" id="save-note-input" placeholder="输入备注名称（可选）" autofocus>' +
    '<div class="save-dialog-btns">' +
    '<button class="btn-cancel" id="btn-cancel-save">取消</button>' +
    '<button class="btn-save" id="btn-confirm-save">保存</button>' +
    '</div>' +
    '</div>';
  document.body.appendChild(dlg);

  var input = $('save-note-input');
  input.focus();

  $('btn-cancel-save').onclick = function() { dlg.remove(); };
  $('btn-confirm-save').onclick = function() { doSaveSegment(dlg, input.value); };
  input.addEventListener('keydown', function(e) {
    if (e.key === 'Enter') doSaveSegment(dlg, input.value);
    if (e.key === 'Escape') dlg.remove();
  });
  dlg.addEventListener('click', function(e) { if (e.target === dlg) dlg.remove(); });
}

async function doSaveSegment(dlg, note) {
  dlg.remove();
  try {
    var resp = await fetch('/api/save-segment', {
      method: 'POST',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({
        code: currentCode,
        name: $('stock-input').value.replace(currentCode, '').trim() || currentCode,
        start: selectedStart,
        end: selectedEnd,
        period: currentPeriod,
        note: note || '',
      })
    });
    var data = await resp.json();
    if (data.ok) {
      switchTab('saved');
      showToast('✅ 已保存!');
      log('Segment saved: ' + data.segment.id);
    } else {
      showToast('保存失败，请重试', true);
    }
  } catch(e) {
    showToast('保存失败: ' + e.message, true);
    log('saveSegment error: ' + e.message);
  }
}

async function loadSavedSegments() {
  try {
    var resp = await fetch('/api/saved-segments');
    var segments = await resp.json();
    _savedSegmentsCache = segments;
    // 清理已删除片段的勾选状态
    _checkedSegs.forEach(function(id) {
      if (!segments.some(function(s) { return s.id === id; })) _checkedSegs.delete(id);
    });
    var container = $('saved-list');
    var badge = $('saved-badge');
    updateBatchBtn();

    // 更新 badge
    if (segments.length > 0) {
      badge.textContent = segments.length;
      badge.style.display = 'inline-block';
    } else {
      badge.style.display = 'none';
    }

    if (!segments.length) {
      container.innerHTML = '<div class="saved-empty"><div class="icon">📌</div>暂无已保存的走势片段<br><span style="font-size:12px;color:#444">选中走势段后点击「💾 保存此段」</span></div>';
      return;
    }

    var html = '';
    segments.reverse().forEach(function(s) {
      var startDisplay = typeof s.start === 'number' ? timeToDateStr(s.start) : String(s.start).slice(0,10);
      var endDisplay = typeof s.end === 'number' ? timeToDateStr(s.end) : String(s.end).slice(0,10);
      var days = Math.round((new Date(endDisplay) - new Date(startDisplay)) / 86400000) + 1;
      var p = s.period || ((typeof s.start === 'number' || /^\d{10}$/.test(String(s.start))) ? '5min' : 'daily');
      var pLabel = periodNames[p] || p;
      var isCurrent = (p === currentPeriod);
      var safeCode = escHtml(s.code); var safeName = escHtml(s.name); var safeNote = escHtml(s.note || '');
      var safeStart = escHtml(String(s.start)); var safeEnd = escHtml(String(s.end)); var safePeriod = escHtml(p);
      html += '<div class="saved-item" style="' + (isCurrent ? '' : 'opacity:0.55') + '" onclick="useSavedSegment(\'' + safeCode + "','" + safeStart + "','" + safeEnd + "','" + safePeriod + '\')">' +
        '<div style="font-size:14px;color:#e0e0e0;font-weight:bold;margin-bottom:4px">' +
        '<input type="checkbox" class="seg-check" ' + (_checkedSegs.has(s.id) ? 'checked' : '') +
        ' onclick="event.stopPropagation();toggleSegCheck(\'' + s.id + '\', this.checked)"' +
        ' style="margin-right:6px;vertical-align:middle;cursor:pointer" title="勾选后可批量搜索">' +
        (safeNote || safeCode + ' ' + safeName) +
        (isCurrent ? '' : ' <span style="font-size:10px;color:#888;font-weight:normal">[' + pLabel + ']</span>') +
        '</div>' +
        '<div style="font-size:11px;color:#888;margin-bottom:2px">' + safeCode + ' ' + safeName + ' | ' + pLabel + '</div>' +
        '<div style="font-size:11px;color:#666">📅 ' + startDisplay + ' ~ ' + endDisplay + ' (' + days + '天) | 🕐 ' + s.created_at + '</div>' +
        '<div class="saved-actions">' +
        '<button onclick="event.stopPropagation();event.preventDefault();useSavedSegment(\'' + safeCode + "','" + safeStart + "','" + safeEnd + "','" + safePeriod + '\')">🔍 搜索</button>' +
        '<button onclick="event.stopPropagation();event.preventDefault();showMonitorDialog(\'' + s.id + '\')">🔔 监控</button>' +
        '<button class="danger" onclick="event.stopPropagation();event.preventDefault();deleteSegment(\'' + s.id + '\')">✕ 删除</button>' +
        '</div>' +
        '</div>';
    });
    container.innerHTML = html;
    log('Saved segments loaded: ' + segments.length);
  } catch(e) { log('loadSavedSegments error: ' + e.message); }
}

async function deleteSegment(id) {
  await fetch('/api/saved-segments/' + id, { method: 'DELETE' });
  loadSavedSegments();
  resetSelection();
  showToast('已删除');
}

async function useSavedSegment(code, start, end, savedPeriod) {
  // 恢复保存时的周期（兼容旧版本无 period 字段）
  if (!savedPeriod) {
    savedPeriod = (typeof start === 'number' || /^\d{10}$/.test(String(start))) ? '5min' : 'daily';
  }
  $('period-selector').value = savedPeriod;
  currentPeriod = savedPeriod;
  // 切换到搜索结果 Tab
  switchTab('search');
  // 加载保存的片段对应的股票和日期范围
  $('stock-input').value = code;
  await loadStock();

  // 设置日期（统一转成当前图表的数据类型）
  var targetStart = isIntraday() ? Number(start) : String(start);
  var targetEnd = isIntraday() ? Number(end) : String(end);
  selectedStart = targetStart;
  selectedEnd = targetEnd;
  $('date-start').value = timeToDateStr(selectedStart);
  $('date-end').value = timeToDateStr(selectedEnd);

  // 在 chartData 中定位选中区域并缩放到该范围
  zoomToSelection(targetStart, targetEnd);

  refreshMarkers();
  refreshHighlight();
  var periodLabel = periodNames[savedPeriod || 'daily'] || '';
  var bars = countSelectedBars();
  $('hint').innerHTML = '✅ 已加载保存的片段: <b>' + bars + ' 根</b>K线 (' + timeToDateStr(selectedStart) + ' ~ ' + timeToDateStr(selectedEnd) + ', ' + periodLabel + ')，点击「🔍 搜索」查找相似走势';
  $('hint').className = 'hint done';
}

function zoomToSelection(startVal, endVal) {
  if (!chartData || !chartData.length || !chart) return;
  var startIdx = -1, endIdx = -1;
  for (var i = 0; i < chartData.length; i++) {
    var t = chartData[i].time;
    if (t == startVal && startIdx < 0) startIdx = i;
    if (t == endVal) endIdx = i;
  }
  // 没精确匹配到就用最接近的
  if (startIdx < 0 || endIdx < 0) {
    var sNum = Number(startVal), eNum = Number(endVal);
    for (var i = 0; i < chartData.length; i++) {
      var ct = Number(chartData[i].time);
      if (startIdx < 0 && ct >= sNum) startIdx = i;
      if (ct <= eNum) endIdx = i;
    }
  }
  if (startIdx >= 0 && endIdx >= startIdx) {
    // 上下留一点边距
    var pad = Math.max(1, Math.floor((endIdx - startIdx) * 0.1));
    var from = Math.max(0, startIdx - pad);
    var to = Math.min(chartData.length - 1, endIdx + pad);
    chart.timeScale().setVisibleLogicalRange({ from: from, to: to });
  }
}

// ---- 多片段批量搜索（共识榜） ----
var _checkedSegs = new Set();
var _batchRunning = false;

function toggleSegCheck(id, checked) {
  if (checked) _checkedSegs.add(id); else _checkedSegs.delete(id);
  updateBatchBtn();
}

function updateBatchBtn() {
  var btn = $('batch-search-btn');
  if (btn) btn.textContent = '🔍 批量搜索 (' + _checkedSegs.size + ')';
}

function viewMatch(code, type, matchStart, matchEnd, period) {
  // 按片段自己的周期查看标的
  if (period && period !== currentPeriod) {
    $('period-selector').value = period;
    currentPeriod = period;
  }
  viewStock(code, type, matchStart, matchEnd);
}

async function batchSearch() {
  if (_batchRunning) { showToast('批量搜索进行中，请稍候', true); return; }
  var segs = _savedSegmentsCache.filter(function(s) { return _checkedSegs.has(s.id); });
  if (!segs.length) { showToast('请先勾选至少一个已保存片段', true); return; }

  // 批量搜索会重写结果区，与实时刷新互斥，先暂停
  if ($('live-refresh').checked) {
    $('live-refresh').checked = false;
    onLiveRefreshChange();
    showToast('已暂停实时刷新（与批量搜索互斥）');
  }

  _batchRunning = true;
  switchTab('search');
  var market = $('market-filter').value;
  var mode = $('search-mode').value;
  var allHits = [];
  var progressHtml = '';

  for (var i = 0; i < segs.length; i++) {
    var s = segs[i];
    var p = s.period || ((typeof s.start === 'number' || /^\d{10}$/.test(String(s.start))) ? '5min' : 'daily');
    var label = s.note || (s.code + ' ' + (s.name || ''));
    $('search-results').innerHTML =
      '<div class="loading">🔍 批量搜索中 (' + (i + 1) + '/' + segs.length + '): <b>' + escHtml(label) + '</b>（' + (periodNames[p] || p) + '）...</div>' +
      progressHtml;
    try {
      var resp = await fetch('/api/search?code=' + escUrl(s.code) +
        '&start=' + escUrl(String(s.start)) + '&end=' + escUrl(String(s.end)) +
        '&top=30&market=' + escUrl(market) + '&period=' + escUrl(p) + '&mode=' + escUrl(mode));
      var data = await resp.json();
      if (data.detail) throw new Error(data.detail);
      allHits.push({ seg: s, period: p, label: label, results: data.results || [] });
      progressHtml += '<div style="font-size:11px;color:#26a69a;padding:2px 12px">✅ ' + escHtml(label) + ': ' + (data.results || []).length + ' 只命中 (' + data.elapsed + 's)</div>';
    } catch (e) {
      allHits.push({ seg: s, period: p, label: label, results: [], error: e.message });
      progressHtml += '<div style="font-size:11px;color:#e94560;padding:2px 12px">⚠️ ' + escHtml(label) + ': ' + escHtml(e.message) + '</div>';
    }
  }

  renderBatchResults(allHits);
  _batchRunning = false;
}

function renderBatchResults(allHits) {
  // 按标的合并各片段命中 → 共识榜
  var byCode = {};
  allHits.forEach(function(h) {
    h.results.forEach(function(r) {
      if (!byCode[r.code]) byCode[r.code] = { code: r.code, name: r.name, type: r.type, hits: [] };
      byCode[r.code].hits.push({
        seg_label: h.label, period: h.period,
        score: r.score, dtw_dist: r.dtw_dist, pearson_corr: r.pearson_corr,
        match_start: r.match_start, match_end: r.match_end,
      });
    });
  });

  var list = [];
  for (var k in byCode) list.push(byCode[k]);
  list.forEach(function(it) {
    it.hits.sort(function(a, b) { return b.score - a.score; });
    it.best = it.hits[0].score;
  });
  // 命中片段数优先，其次最高分
  list.sort(function(a, b) { return (b.hits.length - a.hits.length) || (b.best - a.best); });

  var segSummary = allHits.map(function(h) {
    return escHtml(h.label) + '(' + h.results.length + ')';
  }).join(' / ');

  var html = '<div style="margin-bottom:10px;color:#999;font-size:12px">🏆 <b>共识榜</b>: ' + allHits.length +
    ' 个片段 → ' + list.length + ' 只标的（按命中片段数排序）<br><span style="color:#666">' + segSummary + '</span></div>';

  if (!list.length) {
    $('search-results').innerHTML = html + '<div class="empty">所有片段均未找到相似走势</div>';
    return;
  }

  list.forEach(function(it, idx) {
    var typeTag = it.type === 'future' ? ' <span style="background:#b8860b;color:#fff;font-size:10px;padding:1px 5px;border-radius:3px">期货</span>' : '';
    var hitBadge = it.hits.length > 1 ?
      ' <span style="background:#e94560;color:#fff;font-size:10px;padding:1px 6px;border-radius:8px">命中 ' + it.hits.length + ' 段</span>' :
      ' <span style="color:#777;font-size:10px">命中 1 段</span>';

    var detail = '';
    it.hits.forEach(function(h) {
      var ms = String(h.match_start || '').replace('T', ' ');
      var me = String(h.match_end || '').replace('T', ' ');
      detail += '<div style="display:flex;justify-content:space-between;align-items:center;padding:5px 8px;background:#13132b;border-radius:4px;margin-top:4px;font-size:11px">' +
        '<div><span style="color:#e94560;font-weight:bold">' + h.score + '%</span>' +
        ' <span style="color:#ccc">' + escHtml(h.seg_label) + '</span>' +
        ' <span style="color:#666">[' + (periodNames[h.period] || h.period) + '] ' + ms + ' ~ ' + me + ' | DTW=' + h.dtw_dist + ' r=' + h.pearson_corr + '</span></div>' +
        '<button onclick="event.stopPropagation();viewMatch(\'' + it.code + "','" + it.type + "','" + escHtml(String(h.match_start || '')) + "','" + escHtml(String(h.match_end || '')) + "','" + h.period + '\')" style="background:#0f3460;color:#4fc3f7;border:1px solid #1a5080;padding:3px 8px;border-radius:3px;cursor:pointer;font-size:11px;white-space:nowrap">📈 查看</button>' +
        '</div>';
    });

    html += '<div class="result-item" onclick="var d=$(\'batch-detail-' + idx + '\'); d.style.display = d.style.display === \'none\' ? \'block\' : \'none\'">' +
      '<div class="result-header"><span class="result-score">' + it.best + '%</span>' +
      '<span class="result-name">' + it.code + ' ' + escHtml(it.name || '') + typeTag + hitBadge + '</span></div>' +
      '<div class="result-bar"><div class="result-bar-fill" style="width:' + it.best + '%"></div></div>' +
      '<div id="batch-detail-' + idx + '" style="display:none;margin-top:6px">' + detail + '</div>' +
      '</div>';
  });

  $('search-results').innerHTML = html;
  log('Batch search done: ' + allHits.length + ' segments → ' + list.length + ' codes');
}

// ---- 实时监控 & 提醒 ----
var _savedSegmentsCache = [];
var _lastUnread = 0;

function showMonitorDialog(segId) {
  var seg = null;
  for (var i = 0; i < _savedSegmentsCache.length; i++) {
    if (_savedSegmentsCache[i].id === segId) { seg = _savedSegmentsCache[i]; break; }
  }
  if (!seg) { showToast('未找到该片段', true); return; }

  var p = seg.period || ((typeof seg.start === 'number' || /^\d{10}$/.test(String(seg.start))) ? '5min' : 'daily');
  var isIntra = ['1min','5min','30min','60min'].indexOf(p) >= 0;
  if (!isIntra && p !== 'daily') {
    showToast('暂不支持 ' + (periodNames[p] || p) + ' 周期的监控（支持分钟级和日线）', true);
    return;
  }

  var old = document.querySelector('.save-dialog-overlay');
  if (old) old.remove();

  var freqHtml = isIntra ?
    '<div style="margin-bottom:12px;font-size:13px;color:#ccc">扫描频率: <select id="mon-freq" style="background:#1a1a2e;border:1px solid #0f3460;color:#e0e0e0;padding:4px 8px;border-radius:3px">' +
    '<option value="1">每 1 分钟</option><option value="5" selected>每 5 分钟</option>' +
    '<option value="15">每 15 分钟</option><option value="30">每 30 分钟</option></select></div>' :
    '<div style="margin-bottom:12px;font-size:13px;color:#ccc">扫描频率: 每日收盘后 (15:30)</div>';

  var startD = typeof seg.start === 'number' ? timeToDateStr(seg.start) : String(seg.start).slice(0,10);
  var endD = typeof seg.end === 'number' ? timeToDateStr(seg.end) : String(seg.end).slice(0,10);

  var dlg = document.createElement('div');
  dlg.className = 'save-dialog-overlay';
  dlg.innerHTML = '<div class="save-dialog">' +
    '<h3>🔔 创建相似度监控</h3>' +
    '<div class="save-dialog-info">' + escHtml(seg.code) + ' ' + escHtml(seg.name || '') + ' | ' + startD + ' ~ ' + endD + ' | ' + (periodNames[p] || p) + '<br>后台定期将该片段与全市场比对，相似度超过阈值时提醒</div>' +
    '<div style="margin-bottom:12px;font-size:13px;color:#ccc">提醒阈值: <input type="number" id="mon-threshold" value="70" min="50" max="99" style="width:70px;background:#1a1a2e;border:1px solid #0f3460;color:#e0e0e0;padding:4px 8px;border-radius:3px;margin:0"> %</div>' +
    freqHtml +
    '<div style="margin-bottom:12px;font-size:13px;color:#ccc">市场范围: <select id="mon-market" style="background:#1a1a2e;border:1px solid #0f3460;color:#e0e0e0;padding:4px 8px;border-radius:3px">' +
    '<option value="all">全部 (A股+期货)</option><option value="stock">仅A股</option><option value="future">仅期货</option></select>' +
    ' 模式: <select id="mon-mode" style="background:#1a1a2e;border:1px solid #0f3460;color:#e0e0e0;padding:4px 8px;border-radius:3px">' +
    '<option value="price">📈 价格形态</option><option value="macd">📊 MACD形态</option></select></div>' +
    '<div class="save-dialog-btns">' +
    '<button class="btn-cancel" id="btn-cancel-mon">取消</button>' +
    '<button class="btn-save" id="btn-confirm-mon">创建监控</button>' +
    '</div></div>';
  document.body.appendChild(dlg);

  $('btn-cancel-mon').onclick = function() { dlg.remove(); };
  $('btn-confirm-mon').onclick = function() { doCreateMonitor(dlg, seg, p, isIntra); };
  dlg.addEventListener('click', function(e) { if (e.target === dlg) dlg.remove(); });
}

async function doCreateMonitor(dlg, seg, period, isIntra) {
  var body = {
    code: seg.code,
    name: seg.name || seg.code,
    start: seg.start,
    end: seg.end,
    period: period,
    note: seg.note || '',
    threshold: parseFloat($('mon-threshold').value) || 70,
    market: $('mon-market').value,
    mode: $('mon-mode').value,
  };
  if (isIntra) body.freq_minutes = parseInt($('mon-freq').value) || 5;
  dlg.remove();
  try {
    var resp = await fetch('/api/monitors', {
      method: 'POST',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify(body)
    });
    var data = await resp.json();
    if (data.ok) {
      showToast('🔔 监控已创建，后台开始扫描');
      switchTab('alerts');
    } else {
      showToast('创建失败', true);
    }
  } catch(e) {
    showToast('创建失败: ' + e.message, true);
  }
}

async function loadAlerts() {
  // 监控项列表
  try {
    var mresp = await fetch('/api/monitors');
    var monitors = await mresp.json();
    var mc = $('monitor-list');
    if (!monitors.length) {
      mc.innerHTML = '<div class="saved-empty" style="padding:14px"><span style="font-size:12px;color:#555">暂无监控<br>在「📌 已保存」片段上点「🔔 监控」创建</span></div>';
    } else {
      var mh = '';
      monitors.forEach(function(m) {
        var isIntra = ['1min','5min','30min','60min'].indexOf(m.period) >= 0;
        var freqLabel = isIntra ? '每' + (m.freq_minutes || 5) + '分钟' : '每日收盘后';
        var startD = typeof m.start === 'number' ? timeToDateStr(m.start) : String(m.start).slice(0,10);
        var endD = typeof m.end === 'number' ? timeToDateStr(m.end) : String(m.end).slice(0,10);
        mh += '<div class="monitor-item' + (m.enabled ? '' : ' paused') + '">' +
          '<div style="font-size:13px;color:#e0e0e0;font-weight:bold">' + escHtml(m.note || (m.code + ' ' + (m.name || ''))) + '</div>' +
          '<div style="font-size:11px;color:#888;margin:3px 0">' + escHtml(m.code) + ' | ' + startD + ' ~ ' + endD + ' | ' + (periodNames[m.period] || m.period) +
          ' | 阈值 ' + m.threshold + '% | ' + freqLabel + (m.mode === 'macd' ? ' | MACD' : '') + '</div>' +
          '<div style="margin-top:4px">' +
          '<button class="m-btn" onclick="toggleMonitor(\'' + m.id + '\',' + (m.enabled ? 'false' : 'true') + ')">' + (m.enabled ? '⏸ 暂停' : '▶ 启用') + '</button>' +
          '<button class="m-btn danger" onclick="deleteMonitor(\'' + m.id + '\')">✕ 删除</button>' +
          '</div></div>';
      });
      mc.innerHTML = mh;
    }
  } catch(e) { log('loadAlerts monitors error: ' + e.message); }

  // 提醒历史
  try {
    var aresp = await fetch('/api/alerts?limit=100');
    var data = await aresp.json();
    var ac = $('alert-list');
    if (!data.alerts.length) {
      ac.innerHTML = '<div class="saved-empty" style="padding:14px"><span style="font-size:12px;color:#555">暂无提醒</span></div>';
      return;
    }
    var ah = '';
    data.alerts.forEach(function(a) {
      var typeTag = a.type === 'future' ? ' <span style="background:#b8860b;color:#fff;font-size:10px;padding:1px 5px;border-radius:3px">期货</span>' : '';
      ah += '<div class="alert-item ' + (a.read ? 'read' : 'unread') + '" onclick="openAlert(\'' + a.id + '\',\'' + escHtml(a.code) + '\',\'' + (a.type || 'stock') + "','" + escHtml(String(a.match_start || '')) + "','" + escHtml(String(a.match_end || '')) + "','" + escHtml(a.period || 'daily') + '\')">' +
        '<div style="display:flex;justify-content:space-between;align-items:center">' +
        '<span style="font-size:16px;font-weight:bold;color:#e94560">' + a.score + '%</span>' +
        '<span style="font-size:13px;color:#e0e0e0">' + escHtml(a.code) + ' ' + escHtml(a.name || '') + typeTag + '</span></div>' +
        '<div style="font-size:11px;color:#888;margin-top:3px">模板: ' + escHtml(a.seg_label || '') + ' | ' + (periodNames[a.period] || a.period || '') + '</div>' +
        '<div style="font-size:11px;color:#666;margin-top:2px">🕐 ' + escHtml(a.triggered_at || '') + (a.read ? '' : ' <span style="color:#e94560">● 未读</span>') + '</div>' +
        '</div>';
    });
    ac.innerHTML = ah;
  } catch(e) { log('loadAlerts error: ' + e.message); }
}

async function toggleMonitor(id, enable) {
  await fetch('/api/monitors/' + id, {
    method: 'PUT',
    headers: {'Content-Type': 'application/json'},
    body: JSON.stringify({ enabled: enable })
  });
  showToast(enable ? '▶ 监控已启用' : '⏸ 监控已暂停');
  loadAlerts();
}

async function deleteMonitor(id) {
  await fetch('/api/monitors/' + id, { method: 'DELETE' });
  showToast('监控已删除');
  loadAlerts();
}

async function openAlert(alertId, code, type, matchStart, matchEnd, period) {
  fetch('/api/alerts/' + alertId + '/read', { method: 'POST' }).then(function() {
    pollAlerts();
    if ($('tab-alerts').classList.contains('active')) loadAlerts();
  });
  // 切换到该提醒的周期并查看标的
  if (period && period !== currentPeriod) {
    $('period-selector').value = period;
    currentPeriod = period;
  }
  switchTab('search');
  viewStock(code, type, matchStart, matchEnd);
}

async function markAllAlertsRead() {
  await fetch('/api/alerts/read-all', { method: 'POST' });
  pollAlerts();
  loadAlerts();
  showToast('已全部标记已读');
}

// ---- 提醒轮询（每 15 秒） ----
async function pollAlerts() {
  try {
    var resp = await fetch('/api/alerts?unread=1&limit=20');
    var data = await resp.json();
    var badge = $('alert-badge');
    if (data.unread > 0) {
      badge.textContent = data.unread;
      badge.style.display = 'inline-block';
    } else {
      badge.style.display = 'none';
    }
    if (data.unread > _lastUnread && data.alerts.length) {
      showAlertPopup(data.alerts[0], data.unread);
      playAlertSound();
      if ($('tab-alerts').classList.contains('active')) loadAlerts();
    }
    _lastUnread = data.unread;
  } catch(e) {}
}

function showAlertPopup(a, unreadCount) {
  var old = document.querySelector('.alert-popup');
  if (old) old.remove();
  var div = document.createElement('div');
  div.className = 'alert-popup';
  div.innerHTML = '<div class="ap-title">🔔 发现高相似走势' + (unreadCount > 1 ? ' (' + unreadCount + ' 条未读)' : '') + '</div>' +
    '<div class="ap-body"><b style="color:#e94560;font-size:16px">' + a.score + '%</b> ' + escHtml(a.code) + ' ' + escHtml(a.name || '') + '</div>' +
    '<div class="ap-sub">模板: ' + escHtml(a.seg_label || '') + ' | 点击查看</div>';
  div.onclick = function() {
    div.remove();
    openAlert(a.id, a.code, a.type || 'stock', String(a.match_start || ''), String(a.match_end || ''), a.period || 'daily');
  };
  document.body.appendChild(div);
  setTimeout(function() { if (div.parentNode) div.remove(); }, 12000);
}

function playAlertSound() {
  try {
    var ctx = new (window.AudioContext || window.webkitAudioContext)();
    var o = ctx.createOscillator();
    var g = ctx.createGain();
    o.connect(g);
    g.connect(ctx.destination);
    o.type = 'sine';
    o.frequency.value = 880;
    g.gain.setValueAtTime(0.001, ctx.currentTime);
    g.gain.exponentialRampToValueAtTime(0.25, ctx.currentTime + 0.05);
    g.gain.exponentialRampToValueAtTime(0.001, ctx.currentTime + 0.6);
    o.start();
    o.stop(ctx.currentTime + 0.7);
    setTimeout(function() { ctx.close(); }, 1000);
  } catch(e) {}
}

// ---- 自动补全 ----
$('stock-input').addEventListener('input', async function() {
  var q = this.value.trim();
  if (q.length < 1) return;
  try {
    var resp = await fetch('/api/stocks?q=' + encodeURIComponent(q));
    var stocks = await resp.json();
    var sug = $('suggestions');
    if (!stocks.length || q.length < 2) { sug.style.display = 'none'; return; }
    sug.innerHTML = stocks.slice(0, 8).map(function(s) {
      var tag = s.market === 'future' ? ' <span style=\"color:#b8860b;font-size:10px\">期货</span>' : '';
      return '<div style="padding:6px 10px;cursor:pointer;font-size:13px"' +
        ' onmouseover="this.style.background=\'#0f3460\'"' +
        ' onmouseout="this.style.background=\'transparent\'"' +
        ' onclick="$(\'stock-input\').value=\'' + s.code + ' ' + s.name + '\';$(\'suggestions\').style.display=\'none\';loadStock()">' +
        s.code + ' ' + s.name + tag + '</div>';
    }).join('');
    sug.style.display = 'block';
  } catch(e) {}
});

// ---- CTP 实时行情 ----

var _ctpEventSource = null;

function toggleCtpDialog() {
  var d = $('ctp-dialog');
  var o = $('ctp-overlay');
  var show = d.style.display === 'none';
  d.style.display = show ? 'block' : 'none';
  o.style.display = show ? 'block' : 'none';
}

function updateCtpStatus(connected) {
  var dot = $('ctp-dot');
  var txt = $('ctp-status-text');
  if (connected) {
    dot.style.background = '#26a69a';
    txt.textContent = 'CTP已连接';
    txt.style.color = '#26a69a';
    $('ctp-connect-btn').style.display = 'none';
    $('ctp-disconnect-btn').style.display = 'block';
  } else {
    dot.style.background = '#555';
    txt.textContent = 'CTP未连接';
    txt.style.color = '#888';
    $('ctp-connect-btn').style.display = 'block';
    $('ctp-disconnect-btn').style.display = 'none';
  }
}

async function ctpConnect() {
  var btn = $('ctp-connect-btn');
  btn.disabled = true;
  btn.textContent = '连接中...';
  $('ctp-msg').textContent = '';
  try {
    var resp = await fetch('/api/ctp/connect', {
      method: 'POST',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({
        front_addr: $('ctp-front').value || undefined,
        broker_id: $('ctp-broker').value || '9999',
        user_id: $('ctp-user').value,
        password: $('ctp-pass').value,
      })
    });
    var data = await resp.json();
    if (data.ok) {
      $('ctp-msg').style.color = '#26a69a';
      $('ctp-msg').textContent = '正在连接...';
      // 轮询状态直到连接成功
      pollCtpStatus();
      // 启动 SSE 接收实时 bar
      startCtpStream();
    } else {
      $('ctp-msg').style.color = '#e94560';
      $('ctp-msg').textContent = '连接失败: ' + (data.error || '未知错误');
    }
  } catch(e) {
    $('ctp-msg').style.color = '#e94560';
    $('ctp-msg').textContent = '请求失败: ' + e.message;
  }
  btn.disabled = false;
  btn.textContent = '连接';
}

async function ctpDisconnect() {
  await fetch('/api/ctp/disconnect', {method: 'POST'});
  updateCtpStatus(false);
  if (_ctpEventSource) { _ctpEventSource.close(); _ctpEventSource = null; }
  $('ctp-msg').textContent = '已断开';
  $('ctp-recent').innerHTML = '';
}

async function pollCtpStatus() {
  for (var i = 0; i < 30; i++) {
    await new Promise(function(r) { setTimeout(r, 1000); });
    try {
      var resp = await fetch('/api/ctp/status');
      var data = await resp.json();
      if (data.connected) {
        updateCtpStatus(true);
        $('ctp-msg').style.color = '#26a69a';
        $('ctp-msg').textContent = '✅ 已连接';
        if (data.recent_bars && data.recent_bars.length > 0) {
          var html = '';
          data.recent_bars.forEach(function(b) {
            html += '<div style="color:#aaa">' + b.code + ' @ ' + b.last_price + ' (' + b.update_time + ')</div>';
          });
          $('ctp-recent').innerHTML = '<div style="color:#4fc3f7;margin-bottom:4px">最近行情:</div>' + html;
        }
        return;
      }
    } catch(e) {}
  }
  $('ctp-msg').style.color = '#e94560';
  $('ctp-msg').textContent = '连接超时，请检查账户信息';
}

function startCtpStream() {
  if (_ctpEventSource) _ctpEventSource.close();
  _ctpEventSource = new EventSource('/api/ctp/stream');
  _ctpEventSource.onmessage = function(event) {
    try {
      var data = JSON.parse(event.data);
      onCtpBar(data.contract, data.bar);
    } catch(e) {}
  };
}

function onCtpBar(contract, bar) {
  // 如果当前查看的合约正是这个，更新图表
  if (currentCode && currentCode === contract) {
    // 更新 chartData 中的进行中 bar
    var found = false;
    for (var i = chartData.length - 1; i >= 0; i--) {
      if (chartData[i].time === bar.date) {
        chartData[i] = { time: bar.date, open: bar.open, high: bar.high, low: bar.low, close: bar.close };
        found = true;
        break;
      }
    }
    if (!found) {
      chartData.push({ time: bar.date, open: bar.open, high: bar.high, low: bar.low, close: bar.close });
    }
    if (candleSeries) {
      try { candleSeries.update({ time: bar.date, open: bar.open, high: bar.high, low: bar.low, close: bar.close }); } catch(e) {}
    }
  }
  // 更新实时行情显示
  $('ctp-recent').innerHTML = '<div style="color:#4fc3f7;margin-bottom:4px">实时行情:</div>' +
    '<div style="color:#26a69a">' + contract + ' @ ' + bar.close + ' (' + bar.date + ')</div>';
}

// 页面关闭时断开 CTP
window.addEventListener('beforeunload', function() {
  if (_ctpEventSource) _ctpEventSource.close();
  fetch('/api/ctp/disconnect', {method: 'POST'});
});

// ---- 启动 ----
(async function start() {
  log('Starting...');

  // 等待图表库加载完成（最多等 5 秒）
  for (var _w = 0; _w < 50; _w++) {
    if (typeof LightweightCharts !== 'undefined' || typeof createChart !== 'undefined') break;
    await new Promise(function(r) { setTimeout(r, 100); });
  }
  if (typeof LightweightCharts === 'undefined' && typeof createChart === 'undefined') {
    document.body.innerHTML = '<div style="color:red;padding:40px;text-align:center">图表库加载失败，请检查网络后刷新页面</div>';
    return;
  }
  log('Chart lib OK (waited ' + (_w * 100) + 'ms)');

  // 等待 DOM 布局完成
  await new Promise(function(r) { setTimeout(r, 500); });

  // 加载统计
  try {
    var resp = await fetch('/api/stats');
    var stats = await resp.json();
    if (stats.status === 'ready') {
      $('stats-info').textContent = 'A股 ' + (stats.stock_count||0) + ' + 期货 ' + (stats.future_count||0) + ' = ' + (stats.total_count||0) + ' 标的';
    }
  } catch(e) {}

  // 等待 DOM 布局完成
  await new Promise(function(r) { setTimeout(r, 600); });

  // 加载统计
  try {
    var resp = await fetch('/api/stats');
    var stats = await resp.json();
    if (stats.status === 'ready') {
      $('stats-info').textContent = 'A股 ' + (stats.stock_count||0) + ' + 期货 ' + (stats.future_count||0) + ' = ' + (stats.total_count||0) + ' 标的';
    }
  } catch(e) {}

  // 预加载图表
  createCandleChart();
  createMACDChart();

  // 加载已保存片段和自选
  loadSavedSegments();
  loadWatchlist();

  // 启动提醒轮询（每 15 秒）
  pollAlerts();
  setInterval(pollAlerts, 15000);

  // 初始化搜索模式UI（默认纯形态）
  try { onSearchModeChange(); } catch(e) { console.error(e); }

  // 加载默认股票
  $('stock-input').value = '600519 贵州茅台';
  try { await loadStock(); } catch(e) { console.error('startup loadStock error:', e); showError('启动加载失败: ' + e.message); }
  // ResizeObserver 自动处理尺寸适配，首次手动触发一次
  resizeCharts();

  log('Ready!');
})();