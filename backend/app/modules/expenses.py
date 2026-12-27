from collections import defaultdict
from datetime import datetime, timedelta, timezone
from io import BytesIO
from time import time
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Body, Depends, Form, HTTPException, Query, Request, Response, UploadFile
from openpyxl import Workbook
from openpyxl.formatting.rule import CellIsRule, FormulaRule
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter
from PIL import Image
from pydantic import BaseModel, Field, ValidationError
from pypdf import PdfReader
from pypdf.errors import DependencyError, PyPdfError
from sqlalchemy import ForeignKey, delete, func, literal_column, select, update
from sqlalchemy.dialects.sqlite import insert
from sqlalchemy.orm import Mapped, Session, mapped_column, relationship

from app.core.database import Base
from app.modules.inbox import Activity, ActivityTrash, ExpenseNotice, Notification, next_activity_id
from app.modules.invoices import InvoiceEdit, InvoiceRecord, has_fields, parse_invoice, save_manual
from app.modules.invoices import view as invoice_view
from app.modules.tasks import check_group
from app.modules.users.access import audit, grants
from app.modules.users.models import DirectoryMember, User

STATUS = {"pending": "待审核", "approved": "已通过", "rejected": "已驳回", "paid": "已打款"}
BEIJING = timezone(timedelta(hours=8))
PRIVATE = {"Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff"}
MAX_INVOICE_BYTES = 8 * 1024 * 1024


class Expense(Base):
    __tablename__ = "expenses"

    id: Mapped[UUID] = mapped_column(primary_key=True)
    tenant_key: Mapped[str] = mapped_column(index=True)
    applicant_id: Mapped[int] = mapped_column(ForeignKey("users.id"), index=True)
    applicant: Mapped[User] = relationship(lazy="joined", foreign_keys=[applicant_id])
    title: Mapped[str]
    group: Mapped[str]
    cents: Mapped[int]
    purchase_cents: Mapped[int | None]
    payment_cents: Mapped[int | None]
    created_at: Mapped[float] = mapped_column(default=time)
    status: Mapped[str] = mapped_column(default="pending")
    version: Mapped[int] = mapped_column(default=1)
    reviewer_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    reviewer: Mapped[str | None]
    reviewed_at: Mapped[float | None]
    reason: Mapped[str | None]
    payer_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    payer: Mapped[str | None]
    paid_at: Mapped[float | None]
    invoice: Mapped[bytes | None] = mapped_column(deferred=True)
    payment: Mapped[bytes | None] = mapped_column(deferred=True)
    purchase: Mapped[bytes | None] = mapped_column(deferred=True)


class Decision(BaseModel):
    action: Literal["approve", "reject", "pay"]
    reason: str = Field(default="", max_length=500)
    version: int | None = Field(default=None, ge=1)


def check_version(current, version):
    # 写请求已取得 SQLite 写锁。旧客户端可省略版本，当前页面必须匹配所见的单据。
    if version is not None and current != version:
        raise HTTPException(409, "报销单已更新，请重新核对金额和凭证后再操作")


def timestamp(value):
    if value is not None:
        return datetime.fromtimestamp(value, BEIJING).strftime("%Y-%m-%d %H:%M:%S")


def expense_query(user, *, write: bool):
    query = select(Expense, Expense.invoice.is_not(None), Expense.payment.is_not(None), Expense.purchase.is_not(None)).where(
        Expense.tenant_key == user.tenant_key,
    )
    # 管理员有全队只读权限。修改他人的单据、识别和补填发票仍需财务授权。
    if not grants(user).finance and (write or user.role != "captain"):
        query = query.where(Expense.applicant_id == user.id)
    return query.order_by(Expense.created_at.desc())


def expense_member(db, user):
    return user.active and db.get(DirectoryMember, user.id) is not None


def evidence_metadata(db, user):
    if not expense_member(db, user):
        return
    query = expense_query(user, write=False).with_only_columns(
        Expense.id, Expense.title, Expense.group, Expense.status, Expense.applicant_id, User.name,
        Expense.version, Expense.created_at,
        literal_column("expenses.rowid").label("row_id"), func.length(Expense.invoice).label("invoice"),
        func.length(Expense.payment).label("payment"), func.length(Expense.purchase).label("purchase"),
    ).join(User, User.id == Expense.applicant_id).order_by(None)
    connection = db.connection().connection.driver_connection
    for row in db.execute(query):
        if row.invoice:
            # SQLite 的 substr(BLOB) 会加载整份发票。只读取文件头以兼容旧版 JPEG。
            with connection.blobopen("expenses", "invoice", row.row_id, readonly=True) as blob:
                ext = "pdf" if blob.read(5) == b"%PDF-" else "jpg"
            yield row, "invoice", "发票", ext, row.invoice
        if row.payment:
            yield row, "payment", "付款截图", "jpg", row.payment
        if row.purchase:
            yield row, "purchase", "订单截图", "jpg", row.purchase


def describe(item, invoice, payment, purchase, fields=None):
    return {
        "id": str(item.id), "title": item.title, "group": item.group, "cents": item.cents,
        "purchase_cents": item.purchase_cents, "payment_cents": item.payment_cents,
        "applicant": item.applicant.name, "applicant_id": item.applicant_id,
        "created_at": timestamp(item.created_at), "status": item.status, "version": item.version,
        "reviewer": item.reviewer, "reviewed_at": timestamp(item.reviewed_at), "reason": item.reason,
        "payer": item.payer, "paid_at": timestamp(item.paid_at),
        "invoice": invoice, "payment": payment, "purchase": purchase, "invoice_fields": fields,
    }


def reports(db, user, ids=None):
    # 一次查询读取同一版本的单据和发票字段，不加载附件原件。
    query = expense_query(user, write=False).add_columns(InvoiceRecord).outerjoin(
        InvoiceRecord, InvoiceRecord.expense_id == Expense.id)
    if ids is not None:
        query = query.where(Expense.id.in_(ids))
    for item, invoice, payment, purchase, record in db.execute(query):
        yield describe(item, invoice, payment, purchase, invoice_view(record))


def read_invoice(upload: UploadFile | None):
    if upload is None:
        return None
    if not (upload.filename or "").lower().endswith(".pdf"):
        raise HTTPException(422, "发票仅支持 PDF 文件")
    data = upload.file.read(MAX_INVOICE_BYTES + 1)
    if len(data) > MAX_INVOICE_BYTES:
        raise HTTPException(422, "发票 PDF 不能超过 8 MB")
    if not data.startswith(b"%PDF-") or not data.rstrip().endswith(b"%%EOF"):
        raise HTTPException(422, "请上传完整的 PDF 发票")
    try:
        reader = PdfReader(BytesIO(data))
        if not reader.pages:
            raise HTTPException(422, "发票 PDF 没有页面")
    except (PyPdfError, DependencyError, ValueError, TypeError, LookupError, OSError, RecursionError) as exc:
        raise HTTPException(422, "无法读取发票，请上传完整且可直接打开的 PDF") from exc
    # 保留原件字节，避免重新编码破坏电子签章。
    return data


def parsed_fields(data):
    fields = parse_invoice(data)
    return {"source": "pdf" if has_fields(fields) else "none", **fields}


def update_invoice(db, expense_id, data, edit):
    record = db.get(InvoiceRecord, expense_id)
    if not data and edit is None:
        return record
    if record is None:
        record = InvoiceRecord(expense_id=expense_id)
        db.add(record)
    if data:
        for key, value in parsed_fields(data).items():
            setattr(record, key, value)
    if edit is not None:
        try:
            body = InvoiceEdit.model_validate_json(edit)
        except ValidationError as exc:
            raise HTTPException(422, "请检查发票日期、金额和项目明细格式") from exc
        save_manual(record, body)
    return record


def read_photo(upload):
    if upload is None:
        return None
    data = upload.file.read(300 * 1024 + 1)
    if len(data) > 300 * 1024:
        raise HTTPException(422, "凭证图片不能超过 300 KB")
    try:
        with Image.open(BytesIO(data), formats=["JPEG"]) as image:
            if max(image.size) > 2560:
                raise HTTPException(422, "图片尺寸过大，请重新上传")
            image.load()
    except (OSError, ValueError, Image.DecompressionBombError) as exc:
        raise HTTPException(422, "请上传完整的 JPEG 凭证图片") from exc
    return data


def item_column(lines, key):
    return "；".join(line.get(key) or "" for line in lines) or None


def yuan(fields, key):
    return None if fields.get(key) is None else fields[key] / 100


def price_comparison(sheet, items):
    sheet.title = "报销统计"
    sheet.sheet_view.showGridLines = False
    sheet.freeze_panes = "C5"
    sheet.merge_cells("A1:B1")
    sheet.merge_cells("A2:B2")
    sheet.merge_cells("A3:J3")
    sheet["A3"] = "单位为元。黄色空格待补填，三价齐全才计入金额总数。差价为最高价减最低价。合计随筛选更新。"
    sheet["A3"].font = Font(color="435872", size=10)
    for row, height in enumerate((24, 32, 24, 26), 1):
        sheet.row_dimensions[row].height = height
    for i, width in enumerate((8, 30, 17, 17, 17, 17, 16, 17, 14, 16, 27, 34, 16, 18, 14), 1):
        sheet.column_dimensions[get_column_letter(i)].width = width

    # 首页自带原始价格。财务可删掉明细、打款汇总两张附表，或在首页直接补价。
    last = len(items) + 4

    def subtotal(col):
        cells = f"{col}5:{col}{last}"
        return f'=IF(SUBTOTAL(2,{cells})>0,ROUND(SUBTOTAL(9,{cells}),2),"")'

    metrics = {
        "A": ("金额总数（最低价合计）", subtotal("F")),
        "C": ("发票价合计", subtotal("C")),
        "D": ("支付价合计", subtotal("D")),
        "E": ("购买价合计", subtotal("E")),
        "F": ("待补齐（笔）", f"=I2-SUBTOTAL(2,F5:F{last})"),
        "G": ("差价合计", subtotal("G")),
        "H": ("申请金额合计", subtotal("H")),
        "I": ("报销笔数", f"=SUBTOTAL(2,A5:A{last})"),
        "J": ("发票附件数", f"=SUBTOTAL(3,O5:O{last})"),
    }
    for col, (title, formula) in metrics.items():
        label, value = sheet[col + "1"], sheet[col + "2"]
        label.value, value.value = title, formula if items else 0
        for cell in (label, value):
            cell.fill = PatternFill("solid", fgColor="16488C" if col == "A" else "EAF2FF")
            cell.font = Font(bold=True, color="FFFFFF" if col == "A" else "173C69",
                             size=11 if cell == label else 14)
            cell.alignment = Alignment(horizontal="center", vertical="center")
        if col not in ("F", "I", "J"):
            value.number_format = "#,##0.00"
    headers = ["序号", "物品", "发票价", "支付价", "购买价", "最低价", "差价", "申请金额",
               "状态", "开票日期", "发票号", "公司（销售方）", "申请人", "小组", "发票附件"]
    for index, title in enumerate(headers, 1):
        cell = sheet.cell(4, index, title)
        cell.fill = PatternFill("solid", fgColor="305EC7")
        cell.font = Font(bold=True, color="FFFFFF", size=11)
        cell.alignment = Alignment(horizontal="center", vertical="center")
    if not items:
        return
    sheet.auto_filter.ref = f"A4:O{last}"
    for row, item in enumerate(items, 5):
        fields = item["invoice_fields"] or {}
        names = [line["name"] for line in fields.get("items") or [] if line.get("name")]
        prices = f"C{row}:E{row}"
        sheet.append([row - 4, "；".join(names) or item["title"], yuan(fields, "total_cents"),
                      yuan(item, "payment_cents"), yuan(item, "purchase_cents"),
                      f'=IF(COUNT({prices})=3,MIN({prices}),"")',
                      f'=IF(ISNUMBER(F{row}),ROUND(MAX({prices})-F{row},2),"")',
                      item["cents"] / 100, STATUS[item["status"]], fields.get("issued_on"),
                      fields.get("number"), fields.get("seller_name"), item["applicant"], item["group"],
                      "有" if item["invoice"] else None])
        for index in range(1, len(headers) + 1):
            cell = sheet.cell(row, index)
            if cell.column not in (6, 7) and isinstance(cell.value, str):
                cell.data_type = "s"
            if 3 <= cell.column <= 8:
                cell.number_format = "#,##0.00"
            cell.alignment = Alignment(horizontal="center" if index in (1, 9, 10, 15) else "general",
                                       vertical="center", wrap_text=index in (2, 11, 12, 13, 14))
            if row % 2 == 0:
                cell.fill = PatternFill("solid", fgColor="F2F7FC")
    warn = PatternFill("solid", fgColor="FFF0BF")
    sheet.conditional_formatting.add(f"C5:E{last}", FormulaRule(formula=["NOT(ISNUMBER(C5))"], fill=warn))
    sheet.conditional_formatting.add("F2", CellIsRule(operator="greaterThan", formula=["0"], fill=warn))
    sheet.conditional_formatting.add(f"G5:G{last}", FormulaRule(
        formula=["AND(ISNUMBER(G5),G5>0)"], fill=PatternFill("solid", fgColor="FFE1D6")))


def spreadsheet(items):
    book = Workbook()
    price_comparison(book.active, items)
    detail = book.create_sheet("报销明细")
    detail.append(["提交时间", "申请人", "小组", "用途", "金额（元）", "状态", "审核人", "审核时间",
                   "驳回原因", "打款登记人", "打款时间", "单据编号",
                   "发票号码", "开票日期", "购买方", "销售方", "项目", "单价", "价税合计（元）",
                   "购买方税号", "销售方税号", "数量", "项目金额（元）", "不含税合计（元）", "税额（元）"])
    totals = defaultdict(int)
    for item in items:
        fields = item["invoice_fields"] or {}
        lines = fields.get("items") or []
        detail.append([item["created_at"], item["applicant"], item["group"], item["title"],
                       item["cents"] / 100, STATUS[item["status"]], item["reviewer"], item["reviewed_at"],
                       item["reason"], item["payer"], item["paid_at"], item["id"],
                       fields.get("number"), fields.get("issued_on"), fields.get("buyer_name"),
                       fields.get("seller_name"), item_column(lines, "name"), item_column(lines, "unit_price"),
                       yuan(fields, "total_cents"), fields.get("buyer_tax_id"), fields.get("seller_tax_id"),
                       item_column(lines, "quantity"), item_column(lines, "amount"),
                       yuan(fields, "amount_cents"), yuan(fields, "tax_cents")])
        if item["paid_at"]:
            totals[item["paid_at"][:7], item["group"]] += item["cents"]
    summary = book.create_sheet("打款汇总")
    summary.append(["打款月份", "小组", "已打款（元）"])
    for (month, group), cents in sorted(totals.items()):
        summary.append([month, group, cents / 100])
    for sheet, money_columns in ((detail, (5, 19, 24, 25)), (summary, (3,))):
        sheet.freeze_panes = "A2"
        sheet.auto_filter.ref = sheet.dimensions
        for cell in sheet[1]:
            cell.font = Font(bold=True, color="FFFFFF")
            cell.fill = PatternFill("solid", fgColor="305EC7")
            sheet.column_dimensions[cell.column_letter].width = 23
        for row in sheet.iter_rows(min_row=2):
            for cell in row:
                # 申请人、用途等自由文本始终作为纯文本写入。
                if isinstance(cell.value, str):
                    cell.data_type = "s"
            for money_column in money_columns:
                row[money_column - 1].number_format = '#,##0.00'
    buffer = BytesIO()
    book.save(buffer)
    return Response(buffer.getvalue(), media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                    headers={**PRIVATE, "Content-Disposition": 'attachment; filename="DT46-expenses.xlsx"'})


async def price_fields(request: Request,
                       purchase_cents: Annotated[int | None, Form(ge=0, le=999999999)] = None,
                       payment_cents: Annotated[int | None, Form(ge=0, le=999999999)] = None):
    # 旧客户端省略字段时保留已有价格，新表单可显式提交空值清除。
    form = await request.form()
    prices = {"purchase_cents": purchase_cents, "payment_cents": payment_cents}
    return {key: value for key, value in prices.items() if key in form}


def expense_router(session, current_user, notifications_enabled):
    router = APIRouter(prefix="/api/expenses")

    def member(user: User = Depends(current_user), db: Session = Depends(session)):
        if not expense_member(db, user):
            raise HTTPException(403, "请联系管理员同步战队成员")
        return user

    def finance(user: User = Depends(member)):
        if not grants(user).finance:
            raise HTTPException(403, "需要财务权限")
        return user

    @router.get("/summary")
    def summary(response: Response, user: User = Depends(member), db: Session = Depends(session)):
        access = grants(user)
        if not (access.finance or access.budget):
            raise HTTPException(403, "需要预算查看权限")
        response.headers.update(PRIVATE)
        totals = defaultdict(int)
        rows = select(Expense.paid_at, Expense.group, Expense.cents).where(
            Expense.tenant_key == user.tenant_key, Expense.status == "paid", Expense.paid_at.is_not(None),
        )
        for paid_at, group, cents in db.execute(rows):
            totals[timestamp(paid_at)[:7], group] += cents
        return [dict(month=month, group=group, cents=cents) for (month, group), cents in sorted(totals.items())]

    @router.get("")
    def listing(response: Response, user: User = Depends(member), db: Session = Depends(session)):
        response.headers.update(PRIVATE)
        return list(reports(db, user))

    @router.get("/export")
    def export(month: str = "", group: str = "", status: str = "",
               user: User = Depends(finance), db: Session = Depends(session)):
        rows = []
        for report in reports(db, user):
            date = report["paid_at"] if status == "paid" else report["created_at"]
            if (status and report["status"] != status) or (group and report["group"] != group):
                continue
            if month and date[:7] != month:
                continue
            rows.append(report)
        return spreadsheet(rows)

    @router.post("/export")
    def export_selection(versions: Annotated[dict[UUID, int], Body(min_length=1)],
                         user: User = Depends(finance), db: Session = Depends(session)):
        rows = list(reports(db, user, versions.keys()))
        if len(rows) != len(versions) or any(versions[UUID(row["id"])] != row["version"] for row in rows):
            raise HTTPException(409, "报销记录已变化，请核对后重新导出")
        # 表格生成只使用查询快照，及时释放 SQLite 写锁。
        db.commit()
        return spreadsheet(rows)

    @router.get("/{expense_id}/{kind}")
    def evidence(expense_id: UUID, kind: Literal["invoice", "payment", "purchase"],
                 version: int | None = None,
                 user: User = Depends(member), db: Session = Depends(session)):
        query = expense_query(user, write=False).with_only_columns(Expense.version, getattr(Expense, kind))
        row = db.execute(query.where(Expense.id == expense_id)).one_or_none()
        if not row or not row[1]:
            raise HTTPException(404, "凭证不存在或无权查看")
        current, content = row
        check_version(current, version)
        if kind == "invoice" and content.startswith(b"%PDF-"):
            return Response(content, media_type="application/pdf", headers={
                **PRIVATE, "Content-Disposition": f'inline; filename="invoice-{expense_id}.pdf"',
            })
        # 旧版发票与付款截图均以 JPEG 保存。
        return Response(content, media_type="image/jpeg", headers=PRIVATE)

    @router.post("/invoice-preview")
    def preview(invoice: UploadFile, user: User = Depends(member), db: Session = Depends(session)):
        # 预览只读取本次上传，解析前释放鉴权取得的写锁。
        db.rollback()
        return parsed_fields(read_invoice(invoice))

    @router.post("", status_code=201)
    def submit(id: Annotated[UUID, Form()], title: Annotated[str, Form(max_length=120)],
               group: Annotated[str, Form(max_length=120)], cents: Annotated[int, Form(gt=0, le=999999999)],
               prices: Annotated[dict, Depends(price_fields)],
               purchase: UploadFile | None = None,
               invoice: UploadFile | None = None, payment: UploadFile | None = None,
               invoice_edit: Annotated[str | None, Form(max_length=50000)] = None,
               user: User = Depends(member), db: Session = Depends(session)):
        title = title.strip()
        if not title or any(ord(char) < 32 for char in title):
            raise HTTPException(422, "请填写报销用途")
        if not invoice and not payment:
            raise HTTPException(422, "请上传 PDF 发票或付款截图")
        data = read_invoice(invoice)
        fields = dict(applicant_id=user.id, tenant_key=user.tenant_key, title=title, group=group, cents=cents,
                      invoice=data, payment=read_photo(payment), purchase=read_photo(purchase), **prices)
        created = db.execute(insert(Expense).values(id=id, **fields).on_conflict_do_nothing()).rowcount
        item = db.get(Expense, id)
        if created:
            check_group(db, user, group)
            record = update_invoice(db, id, data, invoice_edit)
        else:
            if any(getattr(item, key) != value for key, value in fields.items()):
                raise HTTPException(409, "单据编号已使用，请刷新后核对记录")
            record = db.get(InvoiceRecord, id)
        result = describe(item, bool(invoice), bool(payment), bool(purchase), invoice_view(record))
        db.commit()
        return result

    @router.put("/{expense_id}")
    @router.post("/{expense_id}/revise")
    def revise(request: Request, expense_id: UUID, title: Annotated[str, Form(max_length=120)],
               group: Annotated[str, Form(max_length=120)], cents: Annotated[int, Form(gt=0, le=999999999)],
               prices: Annotated[dict, Depends(price_fields)],
               purchase: UploadFile | None = None,
               version: Annotated[int | None, Form(ge=1)] = None,
               invoice: UploadFile | None = None, payment: UploadFile | None = None,
               invoice_edit: Annotated[str | None, Form(max_length=50000)] = None,
               user: User = Depends(member), db: Session = Depends(session)):
        resubmit = request.method == "POST"
        title = title.strip()
        if not title or any(ord(char) < 32 for char in title):
            raise HTTPException(422, "请填写报销用途")
        row = db.execute(expense_query(user, write=True).where(Expense.id == expense_id)).one_or_none()
        if not row or (resubmit and row[0].applicant_id != user.id):
            raise HTTPException(404, "报销单不存在")
        item, has_invoice, has_payment, has_purchase = row
        if not resubmit and version is None:
            raise HTTPException(422, "请提供报销单版本")
        check_version(item.version, version)
        if item.status not in ("pending", "rejected") or (resubmit and item.status != "rejected"):
            raise HTTPException(409, "报销状态已变化，请刷新后核对")
        if group != item.group:
            check_group(db, user, group)
        data = read_invoice(invoice)
        photo = read_photo(payment)
        order = read_photo(purchase)
        old_cents = item.cents
        item.title, item.group, item.cents = title, group, cents
        if photo or "payment_cents" in prices:
            item.payment_cents = prices.get("payment_cents")
        if order or "purchase_cents" in prices:
            item.purchase_cents = prices.get("purchase_cents")
        item.version += 1
        if data:
            item.invoice = data
        if photo:
            item.payment = photo
        if order:
            item.purchase = order
        record = update_invoice(db, expense_id, data, invoice_edit)
        if resubmit:
            item.status = "pending"
            item.reviewer_id = item.reviewer = item.reviewed_at = item.reason = None
            db.execute(update(ExpenseNotice).where(
                ExpenseNotice.expense_id == expense_id, ExpenseNotice.next_attempt.is_not(None),
            ).values(next_attempt=None))
        audit(db, user, "重新提交报销" if resubmit else "修改报销",
              f"{item.id} · {old_cents} 分 → {item.cents} 分", item.applicant)
        result = describe(item, has_invoice or bool(data), has_payment or bool(photo),
                          has_purchase or bool(order), invoice_view(record))
        db.commit()
        return result

    @router.delete("/{expense_id}", status_code=204)
    def remove(expense_id: UUID, version: Annotated[int, Query(ge=1)],
               user: User = Depends(member), db: Session = Depends(session)):
        item = db.scalar(expense_query(user, write=True).where(Expense.id == expense_id, Expense.applicant_id == user.id))
        if not item:
            raise HTTPException(404, "报销单不存在")
        check_version(item.version, version)
        if item.status != "rejected":
            raise HTTPException(409, "只能删除已驳回的报销单")
        # 清理各次驳回的私信和待发送卡片，保留已用动态序号，避免旧链接指向新消息。
        ids = list(db.scalars(select(ExpenseNotice.activity_id).where(ExpenseNotice.expense_id == item.id)))
        if ids:
            db.execute(insert(ActivityTrash).on_conflict_do_nothing(),
                       [{"activity_id": key, "purged": True} for key in ids])
            db.execute(delete(Notification).where(Notification.activity_id.in_(ids)))
            db.execute(delete(ExpenseNotice).where(ExpenseNotice.expense_id == item.id))
            db.execute(delete(Activity).where(Activity.id.in_(ids)))
        audit(db, user, "删除已驳回报销", str(item.id))
        db.delete(item)
        db.commit()

    @router.post("/{expense_id}/recognize")
    def recognize(expense_id: UUID, version: Annotated[int, Query(ge=1)],
                  user: User = Depends(member), db: Session = Depends(session)):
        row = db.execute(expense_query(user, write=True).where(Expense.id == expense_id)).one_or_none()
        if not row:
            raise HTTPException(404, "报销单不存在")
        item, invoice, payment, purchase = row
        check_version(item.version, version)
        if not grants(user).finance and item.status not in ("pending", "rejected"):
            raise HTTPException(409, "报销已审核通过，请联系财务")
        if not invoice or not item.invoice.startswith(b"%PDF-"):
            raise HTTPException(422, "仅支持识别 PDF 发票，请手动填写")
        record = db.get(InvoiceRecord, expense_id)
        if record and record.source != "none":
            raise HTTPException(409, "已有发票信息，请直接修正")
        record = update_invoice(db, expense_id, item.invoice, None)
        item.version += 1
        audit(db, user, "识别发票信息", str(item.id))
        result = describe(item, invoice, payment, purchase, invoice_view(record))
        db.commit()
        return result

    @router.post("/{expense_id}")
    def decide(expense_id: UUID, body: Decision, user: User = Depends(finance), db: Session = Depends(session)):
        row = db.execute(expense_query(user, write=True).where(Expense.id == expense_id)).one_or_none()
        if not row:
            raise HTTPException(404, "报销单不存在")
        item, invoice, payment, purchase = row
        if item.applicant_id == user.id:
            raise HTTPException(403, "请由其他财务人员处理自己的报销")
        check_version(item.version, body.version)
        paying = body.action == "pay"
        if item.status != ("approved" if paying else "pending"):
            raise HTTPException(409, "报销状态已变化，请刷新后核对")
        if paying:
            item.status = "paid"
            item.payer_id = user.id
            item.payer, item.paid_at = user.name, time()
        else:
            if body.action == "reject":
                item.reason = body.reason.strip()
                if not item.reason or any(ord(c) < 32 and c not in "\r\n\t" for c in item.reason):
                    raise HTTPException(422, "请填写驳回原因")
                item.status = "rejected"
            else:
                item.status = "approved"
            item.reviewer_id = user.id
            item.reviewer, item.reviewed_at = user.name, time()

        item.version += 1
        event = Activity(id=next_activity_id(), tenant_key=user.tenant_key, actor_id=user.id,
                         owner_id=item.applicant_id, action="报销" + STATUS[item.status], title=item.title,
                         group=item.group, shared_completion=False)
        db.add(event)
        db.flush()
        db.add(Notification(recipient_id=item.applicant_id, activity_id=event.id))
        db.add(ExpenseNotice(activity_id=event.id, expense_id=item.id,
                             next_attempt=time() if notifications_enabled else None))
        result = describe(item, invoice, payment, purchase, invoice_view(db.get(InvoiceRecord, item.id)))
        db.commit()
        return result

    @router.put("/{expense_id}/invoice")
    def invoice_fields(expense_id: UUID, body: InvoiceEdit, user: User = Depends(member),
                       db: Session = Depends(session)):
        row = db.execute(expense_query(user, write=True).where(Expense.id == expense_id)).one_or_none()
        if not row:
            raise HTTPException(404, "报销单不存在")
        item, invoice, payment, purchase = row
        # 申请人可以在审核前补填或修改自己单据的发票信息，财务在任何状态都可以。
        if not grants(user).finance and item.status not in ("pending", "rejected"):
            raise HTTPException(409, "报销已审核通过，不能再自行修改发票信息，请联系财务")
        check_version(item.version, body.version)
        record = db.get(InvoiceRecord, expense_id) or InvoiceRecord(expense_id=expense_id)
        save_manual(record, body)
        item.version += 1
        db.add(record)
        audit(db, user, "填写发票信息", f"{item.title} · {item.id}")
        result = describe(item, invoice, payment, purchase, invoice_view(record))
        db.commit()
        return result

    return router
