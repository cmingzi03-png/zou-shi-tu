"""
桌面应用入口 — pywebview 包装 FastAPI + CTP 行情。

流程:
1. 启动 FastAPI 在后台线程
2. 初始化 CTP 行情引擎 (可选, 配置了账户才连)
3. 创建 pywebview 窗口加载 http://localhost:8765
4. 应用退出时清理 CTP 连接
"""
import sys
import threading
from pathlib import Path

import webview
import uvicorn

# 确保项目根目录在 path 中
sys.path.insert(0, str(Path(__file__).parent.parent))

SERVER_HOST = "127.0.0.1"
SERVER_PORT = 8765
SERVER_URL = f"http://{SERVER_HOST}:{SERVER_PORT}"


class DesktopApp:
    def __init__(self):
        self._server_started = threading.Event()
        self._ctp_engine = None
        self._matcher = None

    def start(self):
        """启动桌面应用"""
        # 1. 启动 FastAPI 在后台线程
        server_thread = threading.Thread(
            target=self._run_server, daemon=True
        )
        server_thread.start()

        # 等待服务就绪
        if not self._server_started.wait(timeout=10):
            print("[Desktop] 服务启动超时")
            return

        # 2. 启动 CTP 行情 (如果已配置账户)
        self._start_ctp_if_configured()

        # 3. 创建桌面窗口
        webview.create_window(
            title="K线形态匹配 — 期货实时扫描",
            url=SERVER_URL,
            width=1400,
            height=900,
            min_size=(1024, 680),
        )

        # 4. 启动 webview 事件循环
        webview.start()

        # 5. 退出清理
        self.shutdown()

    def _run_server(self):
        """后台运行 FastAPI"""
        from server import app
        config = uvicorn.Config(
            app, host=SERVER_HOST, port=SERVER_PORT, log_level="warning"
        )
        server = uvicorn.Server(config)

        # 标记就绪的回调
        async def on_startup():
            self._server_started.set()

        app.add_event_handler("startup", on_startup)

        server.run()

    def _start_ctp_if_configured(self):
        """如果配置了 CTP 账户，启动实时行情和匹配引擎"""
        try:
            from ctp_adapter.settings import CtpMdSettings
            from ctp_adapter.md_engine import MdEngine
            from ctp_adapter.tick_store import get_tick_store
            from core.realtime_matcher import RealtimeMatcher
            from core.event_bus import subscribe, emit

            settings = CtpMdSettings.from_env()
            if not settings.is_configured:
                print("[Desktop] 未配置 CTP 账户 (CTP_USER_ID/CTP_PASSWORD)，"
                      "跳过实时行情。可在终端 export 后重启。")
                return

            store = get_tick_store()
            self._ctp_engine = MdEngine(settings)

            # 连接 tick → bar 合成的管道
            def on_ctp_tick(raw_tick):
                from ctp_adapter.data_bridge import tick_to_dict
                d = tick_to_dict(raw_tick)
                inst = d["InstrumentID"]
                if inst:
                    store.on_tick(inst, d)

            self._ctp_engine.on_tick = on_ctp_tick

            # bar 完成 → 事件总线
            store.on_bar_complete = lambda cid, bar: emit("bar.complete", cid, bar)

            # CTP 连接状态 → 事件总线
            self._ctp_engine.on_connected = lambda: emit("ctp.connected")
            self._ctp_engine.on_disconnected = lambda r: emit("ctp.disconnected", r)

            # 启动实时匹配引擎
            self._matcher = RealtimeMatcher()
            self._matcher.start()

            # 高分匹配 → 桌面通知
            from desktop_app.notify import show_alert
            subscribe("match.high_score", show_alert)

            self._ctp_engine.start()
            print("[Desktop] CTP 行情引擎已启动")
        except Exception as e:
            print(f"[Desktop] CTP 初始化失败: {e}")
            import traceback
            traceback.print_exc()

    def shutdown(self):
        """清理资源"""
        if self._ctp_engine:
            self._ctp_engine.stop()
        if self._matcher:
            self._matcher.stop()
        print("[Desktop] 已退出")
