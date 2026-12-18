from hashlib import sha256

from sqlalchemy import ForeignKey, UniqueConstraint, select
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.database import Base


class User(Base):
    __tablename__ = "users"
    __table_args__ = (UniqueConstraint("tenant_key", "open_id"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    tenant_key: Mapped[str]
    open_id: Mapped[str]
    name: Mapped[str]
    avatar_url: Mapped[str] = mapped_column(default="")
    role: Mapped[str] = mapped_column(default="member")
    active: Mapped[bool] = mapped_column(default=True)
    access: Mapped["MemberAccess | None"] = relationship("MemberAccess", lazy="selectin")
    departments: Mapped[list["Department"]] = relationship(
        secondary="department_members", viewonly=True, order_by="Department.name"
    )


class DirectoryMember(Base):
    __tablename__ = "directory_members"
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)


class Department(Base):
    __tablename__ = "departments"
    __table_args__ = (UniqueConstraint("tenant_key", "open_department_id"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    tenant_key: Mapped[str]
    open_department_id: Mapped[str]
    name: Mapped[str]

    @property
    def public_id(self):
        # 同步会重建部门，前端筛选使用跨同步稳定的标识。
        return sha256(self.open_department_id.encode()).hexdigest()[:20]


class DepartmentParent(Base):
    __tablename__ = "department_parents"

    child_id: Mapped[int] = mapped_column(ForeignKey("departments.id", ondelete="CASCADE"), primary_key=True)
    parent_id: Mapped[int] = mapped_column(ForeignKey("departments.id", ondelete="CASCADE"))


class DepartmentMember(Base):
    __tablename__ = "department_members"

    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    department_id: Mapped[int] = mapped_column(ForeignKey("departments.id", ondelete="CASCADE"), primary_key=True)


def group_names(db, tenant_key):
    return db.scalars(select(Department.name).where(Department.tenant_key == tenant_key)
                      .distinct().order_by(Department.name)).all()
