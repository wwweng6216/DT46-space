from contextlib import asynccontextmanager

from fastapi import Depends, FastAPI, HTTPException
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel, Field
from sqlalchemy import case, inspect, select, update
from sqlalchemy.dialects.sqlite import insert
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session, selectinload

from app.core.config import Settings
from app.core.database import Base, create_database
from app.core.security import issue_token, verify_token
from app.integrations.feishu import exchange_code
from app.modules.collaboration import collaboration_router, link_previous_entries
from app.modules.expenses import expense_router
from app.modules.inbox import ActivityDetail, inbox_router, record_task_changes
from app.modules.tasks import task_router
from app.modules.users.directory import sync_directory
from app.modules.users.models import Department, DepartmentParent, DirectoryMember, User
from app.scheduler import start_scheduler


class LoginRequest(BaseModel):
    code: str = Field(min_length=1, max_length=2048)


class FinanceAccess(BaseModel):
    enabled: bool


class Profile(BaseModel):
    id: int
    name: str
    avatar_url: str
    role: str
    departments: list[str]
    department_ids: list[str]


class Group(BaseModel):
    id: str
    name: str
    parent: str | None


class MyProfile(Profile):
    groups: list[str]
    group_tree: list[Group]


def profile(user):
    return Profile(id=user.id, name=user.name, avatar_url=user.avatar_url, role=user.role,
                   departments=[department.name for department in user.departments],
                   department_ids=[department.public_id for department in user.departments])


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or Settings()
    engine = create_database(settings.DATABASE_URL)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        scheduler = None
        try:
            with engine.connect() as connection:
                connection.exec_driver_sql("PRAGMA journal_mode=WAL")
            with engine.begin() as connection:
                connection.exec_driver_sql("BEGIN IMMEDIATE")
                needs_links = not inspect(connection).has_table(ActivityDetail.__tablename__)
                Base.metadata.create_all(connection)
                if needs_links:
                    link_previous_entries(connection)
            if settings.FEISHU_NOTIFICATIONS_ENABLED or settings.FEISHU_DIRECTORY_SYNC_MINUTES:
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
        # OAuth 只返回默认名，已同步的中文姓名由通讯录维护。
        synced = User.id.in_(select(DirectoryMember.user_id))
        statement = insert(User).values(**identity.model_dump())
        statement = statement.on_conflict_do_update(
            index_elements=[User.tenant_key, User.open_id],
            set_={"name": case((synced, User.name), else_=identity.name), "avatar_url": identity.avatar_url},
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

    @app.get("/api/users/me", response_model=MyProfile)
    def me(user: User = Depends(current_user), db: Session = Depends(session)):
        rows = db.execute(
            select(Department, DepartmentParent.parent_id)
            .outerjoin(DepartmentParent, DepartmentParent.child_id == Department.id)
            .where(Department.tenant_key == user.tenant_key).order_by(Department.name, Department.open_department_id)
        ).all()
        ids = {dept.id: dept.public_id for dept, _ in rows}
        tree = [Group(id=ids[dept.id], name=dept.name, parent=ids.get(parent)) for dept, parent in rows]
        return MyProfile(**profile(user).model_dump(), groups=list(dict.fromkeys(g.name for g in tree)), group_tree=tree)

    def captain(user: User = Depends(current_user)):
        if user.role != "captain":
            raise HTTPException(403, "仅队长可管理战队成员")
        return user

    @app.get("/api/members", response_model=list[Profile])
    def members(user: User = Depends(captain), db: Session = Depends(session)):
        roster = db.scalars(
            select(User).join(DirectoryMember).options(selectinload(User.departments))
            .where(User.tenant_key == user.tenant_key, User.active)
            .order_by(User.name, User.id)
        ).all()
        return [profile(member) for member in roster]

    @app.post("/api/members/sync", response_model=list[Profile])
    def sync_members(user: User = Depends(captain), db: Session = Depends(session)):
        sync_directory(db, settings, captain_id=user.id)
        return members(user, db)

    @app.put("/api/members/{member_id}/finance", status_code=204)
    def set_finance(member_id: int, body: FinanceAccess, user: User = Depends(captain),
                    db: Session = Depends(session)):
        result = db.execute(update(User).where(
            User.id == member_id, User.tenant_key == user.tenant_key, User.active,
            User.id.in_(select(DirectoryMember.user_id)), User.role.in_(("member", "finance")),
        ).values(role="finance" if body.enabled else "member"))
        if not result.rowcount:
            raise HTTPException(404, "成员不存在或角色无法修改")
        db.commit()

    app.include_router(expense_router(session, current_user, settings.FEISHU_NOTIFICATIONS_ENABLED))
    app.include_router(task_router(session, current_user, settings.FEISHU_NOTIFICATIONS_ENABLED, record_task_changes))
    app.include_router(inbox_router(session, current_user))
    app.include_router(collaboration_router(session, current_user))
    return app
