from contextlib import asynccontextmanager

from fastapi import Depends, FastAPI, HTTPException
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel, Field
from sqlalchemy import delete, select
from sqlalchemy.dialects.sqlite import insert
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.core.database import Base, create_database
from app.core.security import issue_token, verify_token
from app.integrations.feishu import exchange_code, fetch_members
from app.modules.inbox import inbox_router, record_task_changes
from app.modules.tasks import task_router
from app.modules.users.models import DirectoryMember, User
from app.scheduler import start_scheduler


class LoginRequest(BaseModel):
    code: str = Field(min_length=1, max_length=2048)


class Profile(BaseModel):
    id: int
    name: str
    avatar_url: str
    role: str


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or Settings()
    engine = create_database(settings.DATABASE_URL)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        scheduler = None
        try:
            with engine.connect() as connection:
                connection.exec_driver_sql("PRAGMA journal_mode=WAL")
            Base.metadata.create_all(engine)
            if settings.FEISHU_NOTIFICATIONS_ENABLED:
                scheduler = start_scheduler(engine, settings)
            yield
        finally:
            if scheduler is not None:
                scheduler.shutdown()
            engine.dispose()

    app = FastAPI(
        title="DT46-space",
        lifespan=lifespan,
        openapi_url="/openapi.json" if settings.APP_ENV == "dev" else None,
    )

    def session():
        with Session(engine) as db:
            yield db

    @app.get("/api/health")
    def health(db: Session = Depends(session)):
        try:
            db.scalar(select(User.id).limit(1))
        except SQLAlchemyError as exc:
            raise HTTPException(503, "数据库暂不可用") from exc
        return {"status": "ok"}

    @app.post("/api/auth/feishu")
    def login(body: LoginRequest, db: Session = Depends(session)):
        identity = exchange_code(settings, body.code)
        # 重复登录只更新飞书资料，保留本地角色和停用状态。
        statement = insert(User).values(**identity.model_dump())
        statement = statement.on_conflict_do_update(
            index_elements=[User.tenant_key, User.open_id],
            set_={"name": identity.name, "avatar_url": identity.avatar_url},
        ).returning(User.id, User.active)
        user_id, active = db.execute(statement).one()
        if not active:
            raise HTTPException(403, "此成员已停用")
        db.commit()
        return {"access_token": issue_token(settings, user_id), "token_type": "bearer"}

    def current_user(
        credentials: HTTPAuthorizationCredentials = Depends(HTTPBearer()),
        db: Session = Depends(session),
    ):
        user_id = verify_token(settings, credentials.credentials)
        user = db.get(User, user_id)
        if not user or not user.active or user.tenant_key != settings.FEISHU_TENANT_KEY:
            raise HTTPException(403, "此账号无访问权限")
        return user

    @app.get("/api/users/me", response_model=Profile)
    def me(user: User = Depends(current_user)):
        return user

    def captain(user: User = Depends(current_user)):
        if user.role != "captain":
            raise HTTPException(403, "仅队长可管理战队成员")
        return user

    @app.get("/api/members", response_model=list[Profile])
    def members(user: User = Depends(captain), db: Session = Depends(session)):
        return db.scalars(
            select(User).join(DirectoryMember)
            .where(User.tenant_key == user.tenant_key, User.active)
            .order_by(User.name, User.id)
        ).all()

    @app.post("/api/members/sync", response_model=list[Profile])
    def sync_members(user: User = Depends(captain), db: Session = Depends(session)):
        directory = fetch_members(settings)
        if not any(item.open_id == user.open_id for item in directory):
            raise HTTPException(502, "通讯录未包含当前队长，请核对飞书应用可用范围。")
        # 完整读取后再替换可分配名单，保留历史任务、角色和本地停用标志。
        tenant_users = select(User.id).where(User.tenant_key == user.tenant_key)
        db.execute(delete(DirectoryMember).where(DirectoryMember.user_id.in_(tenant_users)))
        for item in directory:
            statement = insert(User).values(**item.model_dump())
            user_id = db.scalar(statement.on_conflict_do_update(
                index_elements=[User.tenant_key, User.open_id],
                set_={"name": item.name, "avatar_url": item.avatar_url},
            ).returning(User.id))
            db.add(DirectoryMember(user_id=user_id))
        db.commit()
        return members(user, db)

    app.include_router(task_router(session, current_user, settings.FEISHU_NOTIFICATIONS_ENABLED, record_task_changes))
    app.include_router(inbox_router(session, current_user))
    return app
