from threading import Lock

from fastapi import HTTPException
from sqlalchemy import delete, select
from sqlalchemy.dialects.sqlite import insert
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.integrations.feishu import fetch_directory
from app.modules.users.models import Department, DepartmentMember, DepartmentParent, DirectoryMember, User

_sync_lock = Lock()


def sync_directory(db: Session, settings: Settings, captain_id: int | None = None):
    # 单进程部署下，避免慢请求用旧快照覆盖另一次同步。
    if not _sync_lock.acquire(blocking=False):
        raise HTTPException(409, "正在同步飞书通讯录，请稍后刷新。")
    try:
        directory = fetch_directory(settings)
        tenant = settings.FEISHU_TENANT_KEY
        captains = select(User.open_id).where(User.tenant_key == tenant, User.role == "captain", User.active)
        if captain_id is not None:
            captains = captains.where(User.id == captain_id)
        if set(db.scalars(captains)).isdisjoint(item.open_id for item in directory.users):
            raise HTTPException(502, "通讯录未包含有效队长，请核对飞书应用可用范围。")

        # 全部接口成功后才替换名单与部门关系，保留账号、角色、停用状态和历史任务。
        tenant_users = select(User.id).where(User.tenant_key == tenant)
        db.execute(delete(DirectoryMember).where(DirectoryMember.user_id.in_(tenant_users)))
        db.execute(delete(Department).where(Department.tenant_key == tenant))
        user_ids = {}
        for item in directory.users:
            statement = insert(User).values(**item.model_dump())
            user_id = db.scalar(statement.on_conflict_do_update(
                index_elements=[User.tenant_key, User.open_id],
                set_={"name": item.name, "avatar_url": item.avatar_url},
            ).returning(User.id))
            user_ids[item.open_id] = user_id
            db.add(DirectoryMember(user_id=user_id))
        department_ids = {}
        for dept, name in directory.departments.items():
            department_id = db.scalar(insert(Department).values(
                tenant_key=tenant, open_department_id=dept, name=name,
            ).returning(Department.id))
            department_ids[dept] = department_id
            for uid in directory.members[dept] & user_ids.keys():
                db.add(DepartmentMember(user_id=user_ids[uid], department_id=department_id))
        for child, parent in directory.parents.items():
            db.add(DepartmentParent(child_id=department_ids[child], parent_id=department_ids[parent]))
        db.commit()
    finally:
        _sync_lock.release()
