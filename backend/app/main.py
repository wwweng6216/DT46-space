from asyncio import Lock, Semaphore
from contextlib import asynccontextmanager

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel, Field
from sqlalchemy import case, inspect, select
from sqlalchemy.dialects.sqlite import insert
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session, selectinload

from app.core.config import Settings
from app.core.database import Base, create_database
from app.core.security import issue_token, verify_token
from app.integrations.feishu import exchange_code
from app.modules.cards import card_router
from app.modules.collaboration import collaboration_router, link_previous_entries
from app.modules.daily import daily_router
from app.modules.expenses import expense_router
from app.modules.field import field_router
from app.modules.file_library import file_library_router
from app.modules.inbox import ActivityDetail, feed_indexes, inbox_router, record_task_changes
from app.modules.planning import planning_router
from app.modules.portfolio import portfolio_router
from app.modules.reports import report_router
from app.modules.requests import request_router
from app.modules.research import research_router
from app.modules.task_migration import migrate_tasks
from app.modules.tasks import TaskScope, migrate_task_scopes, task_router
from app.modules.users.access import AccessChange, Audit, change_access, grants, migrate_access, scope_ids
from app.modules.users.directory import sync_directory
from app.modules.users.models import Department, DepartmentParent, DirectoryMember, User
from app.scheduler import start_scheduler


class LoginRequest(BaseModel):
    code: str = Field(min_length=1, max_length=2048)


class FinanceAccess(BaseModel):
    enabled: bool


class RosterProfile(BaseModel):
    id: int
    name: str
    avatar_url: str
    role: str
    departments: list[str]
    department_ids: list[str]


class Profile(RosterProfile):
    managed_groups: list[str]
    scope: list[str]
    finance: bool
    budget: bool
    cross_assign: bool
    manage_members: bool
    access_version: int


class Group(BaseModel):
    id: str
    name: str
    parent: str | None


class MyProfile(Profile):
    groups: list[str]
    group_tree: list[Group]


def profile(db, user, *, public=False):
    basic = RosterProfile(id=user.id, name=user.name, avatar_url=user.avatar_url, role=user.role,
                          departments=[department.name for department in user.departments],
                          department_ids=[department.public_id for department in user.departments])
    if public:
        return basic
    access = grants(user)
    return Profile(**basic.model_dump(),
                   managed_groups=access.managed_groups, scope=sorted(scope_ids(db, user)),
                   finance=access.finance, budget=access.budget, cross_assign=access.cross_assign,
                   manage_members=access.manage_members, access_version=access.version)


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or Settings()
    engine = create_database(settings.DATABASE_URL)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        scheduler = None
        app.state.settings = settings
        app.state.writer = Lock()
        # 两核实例上限制同时扫描 SQLite 研发记录的线程，排队时不占连接。
        app.state.research_readers = Semaphore(3)
        try:
            with engine.connect() as connection:
                connection.exec_driver_sql("PRAGMA journal_mode=WAL")
            with engine.begin() as connection:
                connection.exec_driver_sql("BEGIN IMMEDIATE")
                needs_links = not inspect(connection).has_table(ActivityDetail.__tablename__)
                needs_scopes = not inspect(connection).has_table(TaskScope.__tablename__)
                Base.metadata.create_all(connection)
                # create_all 只给新表建索引，已有库也需要补齐动态和未读索引。
                for index in feed_indexes:
                    index.create(connection, checkfirst=True)
                if "disk_id" not in {col["name"] for col in inspect(connection).get_columns("task_entries")}:
                    connection.exec_driver_sql("ALTER TABLE task_entries ADD COLUMN disk_id CHAR(32)")
                if "revision" not in {col["name"] for col in inspect(connection).get_columns("task_entries")}:
                    connection.exec_driver_sql("ALTER TABLE task_entries ADD COLUMN revision INTEGER NOT NULL DEFAULT 1")
                    # 旧版合并跨组需求时，按原事件的时间和作者生成了只读协作记录。
                    connection.exec_driver_sql("""
                        UPDATE task_entries SET revision = 0 WHERE kind = 'comment' AND
                        (task_sequence, author_id, created_at) IN (
                            SELECT m.task_sequence, r.requester_id, r.created_at
                            FROM migrated_request_tasks m JOIN cooperation_requests r ON r.id = m.request_id
                            UNION ALL
                            SELECT m.task_sequence, e.actor_id, e.created_at
                            FROM migrated_request_tasks m JOIN request_events e ON e.request_id = m.request_id
                        )
                    """)
                if "entry_id" not in {col["name"] for col in inspect(connection).get_columns("task_event_notices")}:
                    connection.exec_driver_sql(
                        "ALTER TABLE task_event_notices ADD COLUMN entry_id CHAR(32) REFERENCES task_entries(id) ON DELETE CASCADE"
                    )
                expense_columns = {column["name"] for column in inspect(connection).get_columns("expenses")}
                if "version" not in expense_columns:
                    connection.exec_driver_sql("ALTER TABLE expenses ADD COLUMN version INTEGER NOT NULL DEFAULT 1")
                for column in ("purchase_cents", "payment_cents"):
                    if column not in expense_columns:
                        connection.exec_driver_sql(f"ALTER TABLE expenses ADD COLUMN {column} INTEGER")
                if "purchase" not in expense_columns:
                    connection.exec_driver_sql("ALTER TABLE expenses ADD COLUMN purchase BLOB")
                if needs_scopes:
                    migrate_task_scopes(connection)
                migrate_access(connection)
                if needs_links:
                    link_previous_entries(connection)
                migrate_tasks(connection)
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

    def serialized_write(request: Request):
        return request.method in ("POST", "PUT", "PATCH", "DELETE") and request.url.path not in (
            "/api/members/sync", "/api/auth/feishu", "/api/feishu/cards",
        )

    async def write_turn(request: Request):
        # SQLite 只有一个写者。先在事件循环排队，避免大量线程占着连接等待写锁。
        if serialized_write(request):
            async with request.app.state.writer:
                yield
        elif request.method == "GET" and request.url.path.startswith("/api/research"):
            async with request.app.state.research_readers:
                yield
        else:
            yield

    def session(_=Depends(write_turn)):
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
        request: Request,
        credentials: HTTPAuthorizationCredentials = Depends(HTTPBearer()),
        db: Session = Depends(session),
    ):
        user_id = verify_token(settings, credentials.credentials)
        # 先取得写锁再读取角色，让撤权、派发、验收和最后一名管理员校验串行生效。
        if serialized_write(request):
            db.connection().exec_driver_sql("BEGIN IMMEDIATE")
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
        return MyProfile(**profile(db, user).model_dump(), groups=list(dict.fromkeys(g.name for g in tree)), group_tree=tree)

    def captain(user: User = Depends(current_user)):
        if user.role != "captain":
            raise HTTPException(403, "仅管理员可设置权限")
        return user

    @app.get("/api/members", response_model=list[Profile | RosterProfile])
    def members(user: User = Depends(current_user), db: Session = Depends(session)):
        if not user.active or (user.role != "captain" and not db.get(DirectoryMember, user.id)):
            raise HTTPException(403, "请先同步飞书成员")
        roster = db.scalars(
            select(User).join(DirectoryMember).options(selectinload(User.departments))
            .where(User.tenant_key == user.tenant_key, User.active)
            .order_by(User.name, User.id)
        ).all()
        return [profile(db, member, public=user.role != "captain" and member.id != user.id) for member in roster]

    @app.post("/api/members/sync", response_model=list[Profile | RosterProfile])
    def sync_members(user: User = Depends(current_user), db: Session = Depends(session)):
        if user.role != "captain" and not grants(user).manage_members:
            raise HTTPException(403, "需要成员同步权限")
        sync_directory(db, settings, captain_id=user.id)
        return members(user, db)

    @app.put("/api/members/{member_id}/finance", status_code=204)
    def set_finance(member_id: int, body: FinanceAccess, user: User = Depends(captain),
                    db: Session = Depends(session)):
        change_access(db, user, member_id, body.enabled)

    @app.put("/api/members/{member_id}/access", status_code=204)
    def set_access(member_id: int, body: AccessChange, user: User = Depends(captain),
                   db: Session = Depends(session)):
        change_access(db, user, member_id, body)

    @app.get("/api/members/audit")
    def audit_log(user: User = Depends(captain), db: Session = Depends(session)):
        rows = db.scalars(select(Audit).filter_by(tenant_key=user.tenant_key).order_by(Audit.id.desc()).limit(300))
        return [dict(id=row.id, actor=row.actor, target=row.target, action=row.action,
                     detail=row.detail, time=int(row.created_at * 1000)) for row in rows]

    app.include_router(card_router(session, settings))
    app.include_router(portfolio_router(session, current_user))
    app.include_router(report_router(session, current_user))
    app.include_router(request_router(session, current_user))
    app.include_router(expense_router(session, current_user, settings.FEISHU_NOTIFICATIONS_ENABLED))
    app.include_router(file_library_router(session, current_user))
    app.include_router(research_router(session, current_user, settings.FEISHU_NOTIFICATIONS_ENABLED))
    app.include_router(field_router(session, current_user))
    app.include_router(planning_router(session, current_user))
    app.include_router(daily_router(session, current_user))
    app.include_router(collaboration_router(session, current_user))
    app.include_router(task_router(session, current_user, settings.FEISHU_NOTIFICATIONS_ENABLED, record_task_changes))
    app.include_router(inbox_router(session, current_user))
    return app
