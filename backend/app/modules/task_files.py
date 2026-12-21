from time import time
from urllib.parse import quote
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, HTTPException, Response, UploadFile
from pydantic import BaseModel
from sqlalchemy import ForeignKey, delete, or_, select
from sqlalchemy.orm import Mapped, Session, mapped_column

from app.core.database import Base
from app.modules.users.models import User

MAX_FILE = 8 * 1024 * 1024
STAGING_TIME = 24 * 60 * 60


class TaskFile(Base):
    __tablename__ = "task_files"

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    uploader_id: Mapped[int] = mapped_column(ForeignKey("users.id"))
    created_at: Mapped[float] = mapped_column(default=time)
    task_sequence: Mapped[int | None] = mapped_column(ForeignKey("tasks.sequence", ondelete="CASCADE"), index=True)
    entry_id: Mapped[UUID | None] = mapped_column(ForeignKey("task_entries.id", ondelete="CASCADE"), index=True)
    position: Mapped[int] = mapped_column(default=0)
    filename: Mapped[str]
    content: Mapped[bytes] = mapped_column(deferred=True)


class FileView(BaseModel):
    id: UUID
    filename: str


def read_attachment(file):
    if not file:
        return None, None
    filename = (file.filename or "").replace("\\", "/").split("/")[-1].strip()
    content = file.file.read(MAX_FILE + 1)
    if len(content) > MAX_FILE:
        raise HTTPException(413, "单个附件不能超过 8 MB。")
    if not content or not filename or len(filename) > 180 or not filename.isprintable():
        raise HTTPException(422, "请检查文件名和文件内容。")
    return filename, content


def download_response(filename, content):
    return Response(content, media_type="application/octet-stream", headers={
        "Content-Disposition": "attachment; filename*=UTF-8''" + quote(filename, safe=""),
        "X-Content-Type-Options": "nosniff", "Cache-Control": "private, no-store",
    })


def attach_files(db, user, sequence, ids, entry_id=None):
    """Replace one description or entry's attachments in the caller's transaction."""
    if len(ids) != len(set(ids)):
        raise HTTPException(422, "附件重复。")
    existing = (TaskFile.task_sequence == sequence) & (TaskFile.entry_id == entry_id)
    staged = (TaskFile.task_sequence.is_(None) & (TaskFile.uploader_id == user.id)
              & (TaskFile.created_at >= time() - STAGING_TIME))
    rows = db.scalars(select(TaskFile).where(or_(existing, staged & TaskFile.id.in_(ids))))
    files = {item.id: item for item in rows}
    if set(ids) - files.keys():
        raise HTTPException(422, "附件无效或已过期，请重新上传。")
    for position, file_id in enumerate(ids):
        item = files.pop(file_id)
        item.task_sequence = sequence
        item.entry_id = entry_id
        item.position = position
    for removed in files.values():
        db.delete(removed)


def files_for(db, sequence, entry_id=None) -> list[FileView]:
    query = select(TaskFile.id, TaskFile.filename).where(
        TaskFile.task_sequence == sequence, TaskFile.entry_id == entry_id,
    ).order_by(TaskFile.position)
    return [FileView(id=file_id, filename=name) for file_id, name in db.execute(query)]


def task_file_router(session, current_user, entries_for):
    from app.modules.tasks import Task, TaskEntry

    router = APIRouter(prefix="/uploads")

    @router.post("", response_model=FileView, status_code=201)
    def upload(file: UploadFile, user: User = Depends(current_user), db: Session = Depends(session)):
        filename, content = read_attachment(file)
        db.execute(delete(TaskFile).where(TaskFile.task_sequence.is_(None),
                                          TaskFile.created_at < time() - STAGING_TIME))
        item = TaskFile(uploader_id=user.id, filename=filename, content=content)
        db.add(item)
        db.flush()
        result = FileView(id=item.id, filename=item.filename)
        db.commit()
        return result

    @router.get("/{file_id}")
    def download(file_id: UUID, user: User = Depends(current_user), db: Session = Depends(session)):
        item = db.get(TaskFile, file_id)
        missing = HTTPException(404, "附件不存在或已撤回")
        if not item:
            raise missing
        if item.task_sequence is None:
            if item.uploader_id != user.id or item.created_at < time() - STAGING_TIME:
                raise missing
        else:
            task = db.get(Task, item.task_sequence)
            if not task:
                raise missing
            entries = entries_for(db, user, task.owner_id, task.id)
            if item.entry_id:
                entry = entries.with_only_columns(TaskEntry.id).where(TaskEntry.id == item.entry_id)
                if not db.scalar(entry):
                    raise missing
        return download_response(item.filename, item.content)

    return router
