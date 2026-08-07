"""
CTP 连接配置 — 支持从环境变量加载。

环境变量:
  CTP_FRONT_ADDR  - 行情前置地址 (默认 Simnow)
  CTP_BROKER_ID   - 经纪商代码
  CTP_USER_ID     - 用户代码
  CTP_PASSWORD    - 密码
"""
import os
from dataclasses import dataclass, field


# Simnow 模拟交易行情前置 (2024年7月起, 以 Simnow 官网公告为准)
SIMNOW_MD_FRONT = "tcp://182.254.243.31:30011"

# 主力连续合约 + 活跃品种
DEFAULT_INSTRUMENTS = [
    "rb0", "hc0", "i0", "j0", "jm0",           # 黑色
    "cu0", "al0", "zn0", "ni0", "sn0",         # 有色
    "sc0", "fu0", "bu0", "l0", "pp0", "ta0",   # 化工
    "m0", "y0", "p0", "a0", "c0", "cs0",       # 农产品
    "au0", "ag0",                               # 贵金属
    "IF0", "IC0", "IM0",                        # 股指
]


@dataclass
class CtpMdSettings:
    """CTP 行情连接参数"""
    front_addr: str = SIMNOW_MD_FRONT
    broker_id: str = "9999"
    user_id: str = ""
    password: str = ""
    app_id: str = "simnow_client_test"
    auth_code: str = "0000000000000000"
    instruments: list = field(default_factory=lambda: list(DEFAULT_INSTRUMENTS))

    @classmethod
    def from_env(cls) -> "CtpMdSettings":
        """从环境变量创建配置"""
        return cls(
            front_addr=os.getenv("CTP_FRONT_ADDR", SIMNOW_MD_FRONT),
            broker_id=os.getenv("CTP_BROKER_ID", "9999"),
            user_id=os.getenv("CTP_USER_ID", ""),
            password=os.getenv("CTP_PASSWORD", ""),
        )

    @property
    def is_configured(self) -> bool:
        """是否已配置有效的 CTP 账户"""
        return bool(self.user_id and self.password)
