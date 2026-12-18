from threading import Lock

from fastapi import HTTPException
from sqlalchemy import delete, select, update
from sqlalchemy.dialects.sqlite import insert
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.integrations.feishu import fetch_directory
from app.modules.users.access import audit, grants
from app.modules.users.models import Department, DepartmentMember, DepartmentParent, DirectoryMember, User

_sync_lock = Lock()


def sync_directory(db: Session, settings: Settings, captain_id: int | None = None):
    # 单进程部署下，避免慢请求用旧快照覆盖另一次同步。
    if not _sync_lock.acquire(blocking=False):
        raise HTTPException(409, "正在同步飞书通讯录，请稍后刷新。")
    try:
        directory = fetch_directory(settings)
        tenant = settings.FEISHU_TENANT_KEY
        db.connection().exec_driver_sql("BEGIN IMMEDIATE")
        db.expire_all()
        db.info.clear()
        if captain_id is not None:
            actor = db.get(User, captain_id)
            if not actor or not actor.active or actor.tenant_key != tenant or (
                actor.role != "captain" and not grants(actor).manage_members
            ):
                raise HTTPException(403, "成员同步权限已变更")
            audit(db, actor, "同步通讯录", f"{len(directory.users)} 名成员，{len(directory.departments)} 个小组")
        captains = select(User.open_id).where(User.tenant_key == tenant, User.role == "captain", User.active)
        if set(db.scalars(captains)).isdisjoint(item.open_id for item in directory.users):
            raise HTTPException(502, "通讯录未包含有效管理员，请核对飞书应用可用范围。")

        # 全部接口成功后才替换名单与部门关系，保留账号、角色、停用状态和历史任务。
        tenant_users = select(User.id).where(User.tenant_key == tenant)
        db.execute(update(User).where(
            User.tenant_key == tenant, User.id.in_(select(DirectoryMember.user_id)),
            User.open_id.not_in([item.open_id for item in directory.users]),
        ).values(active=False))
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
