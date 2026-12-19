import secrets
from pathlib import Path
from typing import Literal

from pydantic import Field, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

BACKEND_DIR = Path(__file__).resolve().parents[2]


# * BaseSettings 表示继承能力，继承后，这个类里写的每一个变量名，程序启动时都会自动去 .env 文件里找同名配置来覆盖它
class Settings(BaseSettings):
    # * 运行环境
    model_config = SettingsConfigDict(env_file=BACKEND_DIR / ".env", env_file_encoding="utf-8")
    APP_ENV: Literal["dev", "prod", "production"] = "dev"
    DATABASE_URL: str = "sqlite:///./data/team_space.db"  # 相对路径以 backend 为基准

    # * 登录鉴权配置
    JWT_SECRET_KEY: str = Field(default="", repr=False)
    JWT_ALGORITHM: Literal["HS256"] = "HS256"
    JWT_EXPIRE_HOURS: int = Field(default=168, gt=0)

    # * 飞书开放平台配置
    FEISHU_APP_ID: str = ""          # ! 该应用的账号
    FEISHU_APP_SECRET: str = Field(default="", repr=False)
    FEISHU_TENANT_KEY: str = ""
    FEISHU_NOTIFICATIONS_ENABLED: bool = False
    FEISHU_DIGESTS_ENABLED: bool = False
    FEISHU_CARD_ACTIONS_ENABLED: bool = False
    FEISHU_VERIFICATION_TOKEN: str = Field(default="", repr=False)
    FEISHU_ENCRYPT_KEY: str = Field(default="", repr=False)
    FEISHU_DIRECTORY_SYNC_MINUTES: int = Field(default=0, ge=0)
    FEISHU_REDIRECT_URI: str = "http://127.0.0.1:5173/login/callback"   # * 表示用户跳转到的页面地址（即注册的域名）

    @property
    def card_actions_enabled(self) -> bool:
        return self.FEISHU_CARD_ACTIONS_ENABLED and all(value.strip() for value in (
            self.FEISHU_APP_ID, self.FEISHU_TENANT_KEY, self.FEISHU_VERIFICATION_TOKEN, self.FEISHU_ENCRYPT_KEY,
        ))

    @model_validator(mode="after")
    def check_secret(self):
        if self.APP_ENV == "dev" and not self.JWT_SECRET_KEY:
            self.JWT_SECRET_KEY = secrets.token_urlsafe(32)
        if len(self.JWT_SECRET_KEY.strip()) < 32:
            raise ValueError("请配置至少 32 个字符的随机 JWT_SECRET_KEY")
        return self
