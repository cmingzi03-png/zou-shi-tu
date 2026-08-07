"""
CTP 行情引擎 — 基于 openctp-ctp 封装。
将 C++ 回调风格转为 Python 事件模型。

用法:
    engine = MdEngine(settings)
    engine.on_tick = lambda tick: print(tick['LastPrice'])
    engine.start()
    # ... 行情数据流入 ...
    engine.stop()
"""
import time
from openctp_ctp import mdapi

from .settings import CtpMdSettings


class MdSpi(mdapi.CThostFtdcMdSpi):
    """CTP 行情回调实现"""

    def __init__(self, engine: "MdEngine"):
        super().__init__()
        self._engine = engine

    def OnFrontConnected(self):
        """前置连接成功 → 登录"""
        cfg = self._engine.settings
        try:
            # openctp-ctp 6.7.x 使用 ctypes 结构体而非 dict
            req = mdapi.CThostFtdcReqUserLoginField()
            req.BrokerID = cfg.broker_id
            req.UserID = cfg.user_id
            req.Password = cfg.password
            req.UserProductInfo = "shape_scan"  # 最多11字符
            self._engine._api.ReqUserLogin(req, 0)
        except Exception as e:
            print(f"[CTP] 登录请求失败: {e}")

    def OnRspUserLogin(self, pRspUserLogin, pRspInfo, nRequestID, bIsLast):
        """登录成功 → 订阅行情"""
        err_id = pRspInfo.ErrorID if pRspInfo else -1
        if pRspInfo and err_id == 0:
            insts = self._engine.settings.instruments
            if insts:
                self._engine._api.SubscribeMarketData(
                    [inst.upper().encode() for inst in insts],
                    len(insts)
                )
            self._engine._connected = True
            print(f"[CTP] 登录成功，已订阅 {len(insts)} 个合约")
            if self._engine.on_connected:
                self._engine.on_connected()
        else:
            err_msg = str(pRspInfo.ErrorMsg) if pRspInfo and hasattr(pRspInfo, 'ErrorMsg') else '未知错误'
            print(f"[CTP] 登录失败: ErrorID={err_id} {err_msg}")

    def OnRspSubMarketData(self, pSpecificInstrument, pRspInfo, nRequestID, bIsLast):
        """订阅行情响应"""
        if pRspInfo and pRspInfo.ErrorID != 0:
            inst = pSpecificInstrument.InstrumentID if pSpecificInstrument else "?"
            print(f"[CTP] 订阅 {inst} 失败: {pRspInfo.ErrorMsg}")

    def OnRtnDepthMarketData(self, pDepthMarketData):
        """Tick 行情推送"""
        if pDepthMarketData and self._engine.on_tick:
            # openctp-ctp 6.7 返回 ctypes 结构体，转为 dict 方便下游
            tick = {
                "InstrumentID": pDepthMarketData.InstrumentID,
                "LastPrice": pDepthMarketData.LastPrice,
                "Volume": pDepthMarketData.Volume,
                "OpenPrice": pDepthMarketData.OpenPrice,
                "HighestPrice": pDepthMarketData.HighestPrice,
                "LowestPrice": pDepthMarketData.LowestPrice,
                "PreClosePrice": pDepthMarketData.PreClosePrice,
                "UpdateTime": pDepthMarketData.UpdateTime,
                "UpdateMillisec": pDepthMarketData.UpdateMillisec,
            }
            self._engine.on_tick(tick)

    def OnFrontDisconnected(self, nReason):
        """前置断开"""
        self._engine._connected = False
        print(f"[CTP] 行情前置断开 (reason={nReason})")
        if self._engine.on_disconnected:
            self._engine.on_disconnected(nReason)


class MdEngine:
    """CTP 行情引擎 — 生命周期管理 + 事件回调注册"""

    def __init__(self, settings: CtpMdSettings):
        self.settings = settings
        self._api = None
        self._spi = None
        self._connected = False

        # 事件钩子 (外部赋值)
        self.on_tick = None          # callable(dict)
        self.on_connected = None     # callable()
        self.on_disconnected = None  # callable(int)

    @property
    def connected(self) -> bool:
        return self._connected

    def start(self):
        """初始化并连接 CTP 行情前置"""
        path = f"shape_matcher_{int(time.time())}"
        self._api = mdapi.CThostFtdcMdApi.CreateFtdcMdApi(path)
        self._spi = MdSpi(self)
        self._api.RegisterSpi(self._spi)
        self._api.RegisterFront(self.settings.front_addr)
        self._api.Init()
        print(f"[CTP] 正在连接 {self.settings.front_addr} ...")

    def stop(self):
        """断开连接并释放资源"""
        if self._api:
            self._api.Release()
            self._api = None
        self._connected = False
        print("[CTP] 已断开")
