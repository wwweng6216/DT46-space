from time import time
from typing import Literal

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field, StrictBool
from sqlalchemy import JSON, ForeignKey, select, update
from sqlalchemy.dialects.sqlite import insert
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base
from app.modules.users.models import Department, DepartmentParent, DirectoryMember, User


class MemberAccess(Base):
    __tablename__ = "member_access"

    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    managed_groups: Mapped[list[str]] = mapped_column(JSON, default=list)
    finance: Mapped[bool] = mapped_column(default=False)
    budget: Mapped[bool] = mapped_column(default=False)
    cross_assign: Mapped[bool] = mapped_column(default=False)
    manage_members: Mapped[bool] = mapped_column(default=False)
    version: Mapped[int] = mapped_column(default=0)


class Audit(Base):
    __tablename__ = "access_audit"

    id: Mapped[int] = mapped_column(primary_key=True)
    tenant_key: Mapped[str] = mapped_column(index=True)
    actor: Mapped[str]
    target: Mapped[str]
    action: Mapped[str]
    detail: Mapped[str]
    created_at: Mapped[float] = mapped_column(default=time)


class AccessChange(BaseModel):
    model_config = ConfigDict(extra="forbid")
    role: Literal["captain", "leader", "member"]
    managed_groups: list[str]
    finance: StrictBool
    budget: StrictBool
    cross_assign: StrictBool
    manage_members: StrictBool
    access_version: int = Field(ge=0)


def migrate_access(connection):
    # 显式授权行优先，重启时不能为后来任命的管理员重新打开财务权限。
    old = select(User.id).where(User.role.in_(("captain", "finance")))
    for user_id in connection.scalars(old):
        connection.execute(insert(MemberAccess).values(user_id=user_id, finance=True).on_conflict_do_nothing())
    connection.execute(update(User).where(User.role == "finance").values(role="member"))


def grants(user):
    if user.access:
        return user.access
    return MemberAccess(user_id=user.id, managed_groups=[], finance=user.role in ("captain", "finance"),
                        budget=False, cross_assign=False, manage_members=False, version=0)


def audit(db, actor, action, detail, target=None):
    def label(user):
        return f"{user.name} (#{user.id})" if user else ""

    db.add(Audit(tenant_key=actor.tenant_key, actor=label(actor), target=label(target),
                 action=action, detail=detail))


def department_map(db, tenant_key):
    key = ("departments", tenant_key)
    if key not in db.info:
        departments = db.scalars(select(Department).filter_by(tenant_key=tenant_key))
        db.info[key] = {department.public_id: department for department in departments}
    return db.info[key]


def descendants(db, tenant_key, roots):
    departments = department_map(db, tenant_key)
    ids = {d.id: key for key, d in departments.items()}
    key = ("children", tenant_key)
    if key not in db.info:
        children = {uid: set() for uid in departments}
        for edge in db.scalars(select(DepartmentParent).where(DepartmentParent.child_id.in_(ids))):
            if edge.parent_id in ids:
                children[ids[edge.parent_id]].add(ids[edge.child_id])
        db.info[key] = children
    pending = set(roots) & departments.keys()
    result = set()
    while pending:
        uid = pending.pop()
        result.add(uid)
        pending.update(db.info[key][uid] - result)
    return result


def scope_ids(db, user):
    if user.role == "captain":
        return set(department_map(db, user.tenant_key))
    if user.role == "leader":
        return descendants(db, user.tenant_key, grants(user).managed_groups)
    return set()


def group_leaders(db, tenant_key, public_id):
    leaders = db.scalars(select(User).join(DirectoryMember).where(
        User.tenant_key == tenant_key, User.active, User.role == "leader",
    ))
    return [leader for leader in leaders if public_id in scope_ids(db, leader)]


def member_in_group(db, member, public_id):
    groups = descendants(db, member.tenant_key, [public_id])
    return any(dept.public_id in groups for dept in member.departments)


def change_access(db, actor, member_id, body):
    target = db.scalar(select(User).join(DirectoryMember).where(
        User.id == member_id, User.tenant_key == actor.tenant_key, User.active,
    ))
    if not target:
        raise HTTPException(404, "成员不存在或已停用")
    access = grants(target)
    if isinstance(body, bool):
        # 兼容旧版仅调整财务权限的客户端。
        body = AccessChange(role=target.role, managed_groups=access.managed_groups,
                            finance=body, budget=access.budget, cross_assign=access.cross_assign,
                            manage_members=access.manage_members, access_version=access.version)
    if body.access_version != access.version:
        raise HTTPException(409, "权限已变更，请重新打开成员资料。")
    if target.role == "captain" and body.role != "captain":
        other = db.scalar(select(User.id).join(DirectoryMember).where(
            User.tenant_key == actor.tenant_key, User.active, User.role == "captain", User.id != member_id,
        ))
        if not other:
            raise HTTPException(409, "至少需要保留一名在队管理员。")
    departments = department_map(db, actor.tenant_key)
    if (body.role == "leader") != bool(body.managed_groups) or set(body.managed_groups) - departments.keys():
        raise HTTPException(422, "请为组长选择有效的管理小组。")
    if body.cross_assign and body.role != "leader":
        raise HTTPException(422, "跨组派发授权仅适用于组长。")

    def describe(role, rights):
        labels = [{"captain": "管理员", "leader": "组长", "member": "队员"}[role]]
        labels.extend(departments[g].name if g in departments else "已移除的小组" for g in rights.managed_groups)
        for key, name in (("finance", "财务"), ("budget", "预算查看"), ("cross_assign", "跨组派发"),
                          ("manage_members", "成员同步")):
            if getattr(rights, key):
                labels.append(name)
        return "、".join(labels)

    audit(db, actor, "变更权限", f"{describe(target.role, access)} → {describe(body.role, body)}", target)
    target.role = body.role
    for key, value in body.model_dump(exclude={"role", "access_version"}).items():
        setattr(access, key, value)
    access.version += 1
    target.access = access
    db.commit()
