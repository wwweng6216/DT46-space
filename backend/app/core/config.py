from pathlib import Path
from pydantic_settings import BaseSettings, SettingsConfigDict

# * BaseSettings 表示继承能力，继承后，这个类里写的每一个变量名，程序启动时都会自动去 .env 文件里找同名配置来覆盖它
class Settings(BaseSettings):
    # * 运行环境
    APP_ENV: str = "dev"     # * APP_ENV为运行模式， : str 表示该变量必须是字符串，dev为默认值，代表本地开发模式
    DATABASE_URL: str = "sqlite:///./data/team_space.db"    # * DATABASE_URL为数据库的连接地址，sqlite:/// 表示使用 SQLite 数据库，./data/team_space.db 表示数据库文件存在当前目录下的 data 文件夹里

    # * 登录鉴权配置
    JWT_SECRET_KEY: str = "change-me-in-production"  # * 用来给用户登录凭证（Token）加密签名的“总密钥”  
    JWT_ALGORITHM: str = "HS256"     # * 生成 Token 时使用的加密算法名称，HS256 是最通用的对称加密签名算法
    JWT_EXPIRE_HOURS: int = 168  # * 7 天免重新登录

    # * 飞书开放平台配置
    FEISHU_APP_ID: str = ""          # ! 该应用的账号 
    FEISHU_APP_SECRET: str = ""      # ! 该应用的密码，不能上传到github
    FEISHU_REDIRECT_URI: str = "http://127.0.0.1:5173/login/callback"   # * 表示用户跳转到的页面地址（即注册的域名）

