"""从电子发票 PDF 的文本层提取结构化字段。"""

import re
from datetime import date
from decimal import Decimal, InvalidOperation
from io import BytesIO
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field
from pypdf import PdfReader
from pypdf.errors import DependencyError, PyPdfError
from sqlalchemy import JSON, ForeignKey
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base

# 异常的 PDF 可能抽出巨量文字，只解析前段，避免拖慢请求。
MAX_TEXT = 20000
MAX_ITEMS = 20
# 同一行的文字基线允许的偏差（PDF 坐标单位）。
ROW_TOLERANCE = 4
# 购买方信息、销售方信息、备注在数电票里是竖排单字，抽取时单独成片段。
VERTICAL = {"购", "买", "方", "信", "息", "销", "售", "备", "注"}

NUMBER = re.compile(r"发票号码\s*[：:]?\s*([0-9]{8,20})")
ISSUED = re.compile(
    r"开票日期\s*[：:]?\s*(?:(\d{4})\s*年\s*(\d{1,2})\s*月\s*(\d{1,2})\s*日"
    r"|(\d{4})[-/.](\d{1,2})[-/.](\d{1,2}))"
)
TAX_ID = re.compile(r"(?:统一社会信用代码\s*/\s*)?纳税人识别号\s*[：:]?\s*([0-9A-Z]{15,20})")
# 数电票与旧版电子发票都按「购买方在前、销售方在后」排列。
NAME = re.compile(
    r"名\s*称\s*[：:]\s*(?:\n\s*)?([^\n]+?)\s*"
    r"(?=(?:统一社会信用代码|纳税人识别号|地\s*址|开户行|电\s*话|名\s*称|$))",
    re.MULTILINE,
)
ITEM_LINE = re.compile(r"^\s*\*[^*\n]+\*\s*\S.*$", re.MULTILINE)
TAX_RATE = re.compile(r"\d+(?:\.\d+)?\s*%|免税|不征税|\*{2,}")
NUMBER_TOKEN = re.compile(r"-?\d[\d,]*(?:\.\d+)?")
PLAIN_NUMBER = re.compile(r"-?[\d,]+(?:\.\d+)?")
# 文本层的列顺序固定为「项目名称 规格型号 单位 数量 单价 金额 税率 税额」，
# 名称之后常跟着型号和单位，取名称时按词剔除。
UNITS = {
    "个", "只", "支", "本", "件", "台", "套", "张", "份", "米", "千克", "公斤", "克", "斤",
    "箱", "块", "片", "条", "双", "组", "批", "次", "袋", "瓶", "盒", "包", "卷", "根",
    "把", "副", "枚", "升", "毫升", "吨", "项", "人", "天", "度", "寸", "号", "套件", "台套",
}
SPEC = re.compile(r"^(?=.*\d)[A-Za-z0-9\-_.×*+=/]+$")
TOTAL = re.compile(r"[（(]\s*小\s*写\s*[）)]\s*[¥￥]?\s*(-?[\d,]+\.\d{2})")
SUBTOTAL = re.compile(
    r"合\s*计\s*[¥￥]?\s*(-?[\d,]+\.\d{2})\s*[¥￥]?\s*(-?[\d,]+\.\d{2})"
)


class InvoiceRecord(Base):
    __tablename__ = "invoice_records"

    expense_id: Mapped[UUID] = mapped_column(ForeignKey("expenses.id", ondelete="CASCADE"), primary_key=True)
    # pdf：从 PDF 文本层读取；manual：财务手工填写或修正；none：未能读取文本层。
    source: Mapped[str] = mapped_column(default="none")
    number: Mapped[str | None]
    issued_on: Mapped[str | None]
    buyer_name: Mapped[str | None]
    buyer_tax_id: Mapped[str | None]
    seller_name: Mapped[str | None]
    seller_tax_id: Mapped[str | None]
    items: Mapped[list[dict]] = mapped_column(JSON, default=list)
    amount_cents: Mapped[int | None]
    tax_cents: Mapped[int | None]
    total_cents: Mapped[int | None]


class InvoiceEdit(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    number: str | None = Field(default=None, max_length=40)
    issued_on: date | None = None
    buyer_name: str | None = Field(default=None, max_length=120)
    buyer_tax_id: str | None = Field(default=None, max_length=40)
    seller_name: str | None = Field(default=None, max_length=120)
    seller_tax_id: str | None = Field(default=None, max_length=40)
    item_name: str | None = Field(default=None, max_length=120)
    unit_price: Decimal | None = Field(default=None, ge=0, le=Decimal("999999999.99"))
    total: Decimal | None = Field(default=None, ge=0, le=Decimal("999999999.99"))


def clean(value):
    if value is None:
        return None
    return " ".join(str(value).split())[:200] or None


def cents(value):
    if value is None:
        return None
    try:
        return int((Decimal(str(value).replace(",", "")) * 100).to_integral_value())
    except (InvalidOperation, ValueError):
        return None


def money(value):
    return None if value is None else str(Decimal(value).quantize(Decimal("0.01")))


def normalize(text):
    text = text.replace("\u3000", " ").replace("\xa0", " ")
    lines = (" ".join(line.split()) for line in text.splitlines())
    return "\n".join(line for line in lines if line)[:MAX_TEXT]


def page_lines(page):
    """按坐标把一页的文字重建成行。

    数电票把「标签」和「数值」分成两批绘制，直接按顺序抽取会得到
    「发票号码：」和号码各占一行，标签和数值对不上。用坐标把它们归到同一行再解析。
    """
    chunks = []

    def visit(text, cm, tm, font_dict, font_size):
        piece = (text or "").strip()
        # 购买方、销售方、备注的竖排单字与具体内容无关。
        if not piece or piece in VERTICAL:
            return
        x = tm[4] * cm[0] + tm[5] * cm[2] + cm[4]
        y = tm[4] * cm[1] + tm[5] * cm[3] + cm[5]
        chunks.append((y, x, piece))

    page.extract_text(visitor_text=visit)
    plain = page.extract_text() or ""
    if not chunks or len({round(y) for y, _, _ in chunks}) < 2:
        return [line for line in plain.splitlines() if line.strip()]
    chunks.sort(key=lambda chunk: -chunk[0])
    rows, row, top = [], [], None
    for y, x, piece in chunks:
        if top is not None and abs(top - y) > ROW_TOLERANCE:
            rows.append(row)
            row, top = [], None
        row.append((x, piece))
        top = y if top is None else top
    if row:
        rows.append(row)
    return [" ".join(piece for _, piece in sorted(row)) for row in rows]


def extract_text(data: bytes):
    """返回按行重建后的文本层；图片型 PDF 得到空字符串。"""
    try:
        reader = PdfReader(BytesIO(data))
        return "\n".join("\n".join(page_lines(page)) for page in reader.pages)
    except (PyPdfError, DependencyError, ValueError, TypeError, LookupError, OSError,
            RecursionError, KeyError, AttributeError):
        return ""


def consistent(quantity, price, amount):
    try:
        return abs(Decimal(quantity) * Decimal(price) - Decimal(amount)) <= Decimal("0.05")
    except InvalidOperation:
        return False


def parse_item(line):
    match = re.match(r"\s*\*[^*\n]+\*\s*(.+)$", line)
    if not match:
        return None
    # 税率列带百分号或汉字，先剔除，避免被当成数量。
    rest = TAX_RATE.sub(" ", match.group(1))
    numbers = [token.replace(",", "") for token in NUMBER_TOKEN.findall(rest)]
    if not numbers:
        return None
    # 名称后依次是规格型号、单位、数量和金额，逐词剔除后剩下的就是项目名称。
    words = rest.split()
    while len(words) > 1 and (PLAIN_NUMBER.fullmatch(words[-1]) or words[-1] in UNITS
                             or SPEC.match(words[-1])):
        words.pop()
    name = " ".join(words)
    quantity = price = amount = None
    if len(numbers) >= 4 and consistent(*numbers[-4:-1]):
        quantity, price, amount = numbers[-4], numbers[-3], numbers[-2]
    elif len(numbers) >= 3 and consistent(*numbers[-3:]):
        quantity, price, amount = numbers[-3], numbers[-2], numbers[-1]
    elif len(numbers) >= 3:
        # 数量列留空时只有单价、金额和税额。
        price, amount = numbers[-3], numbers[-2]
    elif len(numbers) == 2:
        amount = numbers[-2]
    return {
        "name": clean(name) or None,
        "quantity": quantity,
        "unit_price": money(price) if price else None,
        "amount": money(amount) if amount else None,
    }


def parse_invoice_text(text: str):
    text = normalize(text)
    names = [clean(value) for value in NAME.findall(text)]
    tax_ids = TAX_ID.findall(text)
    number = NUMBER.search(text)
    issued = ISSUED.search(text)
    total = TOTAL.search(text)
    subtotal = SUBTOTAL.search(text)
    items = [item for item in (parse_item(line) for line in ITEM_LINE.findall(text)) if item]
    fields = {
        "number": number.group(1) if number else None,
        "issued_on": None,
        "buyer_name": names[0] if names else None,
        "buyer_tax_id": tax_ids[0] if tax_ids else None,
        "seller_name": names[1] if len(names) > 1 else None,
        "seller_tax_id": tax_ids[1] if len(tax_ids) > 1 else None,
        "items": items[:MAX_ITEMS],
        "amount_cents": cents(subtotal.group(1)) if subtotal else None,
        "tax_cents": cents(subtotal.group(2)) if subtotal else None,
        "total_cents": cents(total.group(1)) if total else None,
    }
    if issued:
        parts = [group for group in issued.groups() if group is not None]
        try:
            fields["issued_on"] = date(int(parts[0]), int(parts[1]), int(parts[2])).isoformat()
        except (ValueError, IndexError):
            fields["issued_on"] = None
    return fields


def parse_invoice(data: bytes):
    return parse_invoice_text(extract_text(data))


def has_fields(fields):
    return any(value for value in fields.values())


def view(record):
    if record is None:
        return None
    return {
        "source": record.source, "number": record.number, "issued_on": record.issued_on,
        "buyer_name": record.buyer_name, "buyer_tax_id": record.buyer_tax_id,
        "seller_name": record.seller_name, "seller_tax_id": record.seller_tax_id,
        "items": record.items or [], "amount_cents": record.amount_cents,
        "tax_cents": record.tax_cents, "total_cents": record.total_cents,
    }


def save_manual(record, body: InvoiceEdit):
    record.source = "manual"
    record.number = clean(body.number)
    record.issued_on = body.issued_on.isoformat() if body.issued_on else None
    record.buyer_name = clean(body.buyer_name)
    record.buyer_tax_id = clean(body.buyer_tax_id)
    record.seller_name = clean(body.seller_name)
    record.seller_tax_id = clean(body.seller_tax_id)
    record.items = [{
        "name": clean(body.item_name), "quantity": None,
        "unit_price": money(body.unit_price), "amount": money(body.total),
    }] if body.item_name else []
    record.total_cents = cents(body.total) if body.total is not None else None
    return record
