#!/usr/bin/env python3
"""
一键启动桌面应用。

用法:
    python run_desktop.py

CTP 实时行情 (可选):
    需要设置环境变量:
    export CTP_USER_ID=your_user_id
    export CTP_PASSWORD=your_password
    export CTP_BROKER_ID=9999          # 默认 Simnow
    export CTP_FRONT_ADDR=tcp://...    # 默认 Simnow 行情前置

    也可以在 data/monitors.json 中创建监控项，引擎会在 bar 完成时自动扫描。
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))

from desktop_app.main import DesktopApp

if __name__ == "__main__":
    app = DesktopApp()
    app.start()
