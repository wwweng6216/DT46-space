from sqlalchemy import ForeignKey, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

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


class DirectoryMember(Base):
    __tablename__ = "directory_members"
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
