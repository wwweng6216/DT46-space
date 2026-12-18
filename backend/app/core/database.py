from sqlalchemy import create_engine, event
from sqlalchemy.engine import Engine, make_url
from sqlalchemy.orm import DeclarativeBase
from sqlalchemy.pool import QueuePool

from app.core.config import BACKEND_DIR


class Base(DeclarativeBase):
    pass


def create_database(url: str) -> Engine:
    database = make_url(url)
    if database.get_backend_name() != "sqlite":
        raise ValueError("当前版本使用 SQLite，请检查 DATABASE_URL")
    pool_options = {}
    if database.database and database.database != ":memory:":
        path = BACKEND_DIR / database.database
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        database = database.set(database=str(path))
    else:
        # 内存库仅存在于创建它的连接中，跨线程串行复用此连接。
        pool_options = {"poolclass": QueuePool, "pool_size": 1, "max_overflow": 0}

    engine = create_engine(
        database, connect_args={"timeout": 10, "check_same_thread": False}, **pool_options
    )

    @event.listens_for(engine, "connect")
    def configure_sqlite(connection, _):
        connection.execute("PRAGMA foreign_keys=ON")

    return engine
