"""
macOS 系统托盘 (Dock 菜单)。
提供快速操作入口。
"""
import webview


def setup_tray(app: "DesktopApp"):
    """配置托盘行为"""
    # pywebview 的 macOS 支持较为基础。
    # 当前策略: 窗口关闭 → 退出应用 (最常见的桌面行为)
    # 未来可用 rumps 库做真正的系统托盘。
    pass


def close_app(app: "DesktopApp"):
    """退出应用"""
    app.shutdown()
