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
MAX_MONEY = Decimal("999999999.99")
# 同一行的文字基线允许的偏差（PDF 坐标单位）。
ROW_TOLERANCE = 4
# 购买方信息、销售方信息、备注在数电票里是竖排单字，抽取时单独成片段。
VERTICAL = {"购", "买", "方", "信", "息", "销", "售", "备", "注"}

NUMBER = re.compile(r"发票号码\s*[：:]?\s*([0-9]{8,20})")
ISSUED = re.compile(
    r"开票日期\s*[：:]?\s*(?:(\d{4})\s*年\s*(\d{1,2})\s*月\s*(\d{1,2})\s*日"
    r"|(\d{4})[-/.](\d{1,2})[-/.](\d{1,2}))"
)
TAX_ID = re.compile(r"纳税人识别号\s*[：:]?\s*([0-9A-Z]{15,20}(?![0-9A-Z]))?")
# 数电票与旧版电子发票都按「购买方在前、销售方在后」排列。
NAME = re.compile(
    r"名\s*称\s*[：:]\s*(?:\n\s*)?([^\n]+?)\s*"
    r"(?=(?:统一社会信用代码|纳税人识别号|地\s*址|开户行|电\s*话|名\s*称|$))",
    re.MULTILINE,
)
ITEM_LINE = re.compile(r"^\s*\*[^*\n]+\*\s*\S.*$", re.MULTILINE)
TAX_RATE = re.compile(r"\d+(?:\.\d+)?\s*%|免税|不征税|\*{2,}")
PLAIN_NUMBER = re.compile(r"-?\d[\d,]*(?:\.\d+)?")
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
    # pdf：从 PDF 文本层读取；manual：手工填写或修正；none：未能识别字段。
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


class InvoiceLine(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    name: str | None = Field(default=None, max_length=200)
    quantity: Decimal | None = Field(default=None, max_digits=30, decimal_places=15)
    unit_price: Decimal | None = Field(default=None, ge=-MAX_MONEY, le=MAX_MONEY, decimal_places=2)
    amount: Decimal | None = Field(default=None, ge=-MAX_MONEY, le=MAX_MONEY, decimal_places=2)


class InvoiceEdit(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    version: int | None = Field(default=None, ge=1)
    number: str | None = Field(default=None, max_length=40)
    issued_on: date | None = None
    buyer_name: str | None = Field(default=None, max_length=200)
    buyer_tax_id: str | None = Field(default=None, max_length=40)
    seller_name: str | None = Field(default=None, max_length=200)
    seller_tax_id: str | None = Field(default=None, max_length=40)
    item_name: str | None = Field(default=None, max_length=120)
    unit_price: Decimal | None = Field(default=None, ge=0, le=MAX_MONEY)
    items: list[InvoiceLine] | None = Field(default=None, max_length=MAX_ITEMS)
    amount: Decimal | None = Field(default=None, ge=-MAX_MONEY, le=MAX_MONEY, decimal_places=2)
    tax: Decimal | None = Field(default=None, ge=-MAX_MONEY, le=MAX_MONEY, decimal_places=2)
    total: Decimal | None = Field(default=None, ge=0, le=MAX_MONEY, decimal_places=2)


def clean(value):
    if value is None:
        return None
    return " ".join(str(value).split())[:200] or None


def cents(value):
    if value is None:
        return None
    try:
        amount = Decimal(str(value).replace(",", ""))
        if not amount.is_finite() or abs(amount) > MAX_MONEY:
            return None
        return int((amount * 100).to_integral_value())
    except (InvalidOperation, ValueError):
        return None


def money(value):
    value_cents = cents(value)
    return None if value_cents is None else f"{Decimal(value_cents) / 100:.2f}"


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

    plain = page.extract_text(visitor_text=visit) or ""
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
        pages = []
        remaining = MAX_TEXT
        for page in reader.pages:
            text = "\n".join(page_lines(page))
            if text:
                pages.append(text[:remaining])
                remaining -= len(text) + 1
                if remaining <= 0:
                    break
        return "\n".join(pages)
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
    # 税率右侧是税额。只取左侧连续的数值列，避免混入型号里的数字。
    rest, *tax = TAX_RATE.split(match.group(1), maxsplit=1)
    words = rest.split()
    numbers = []
    while len(words) > 1 and PLAIN_NUMBER.fullmatch(words[-1]):
        numbers.append(words.pop().replace(",", ""))
    numbers.reverse()
    if not numbers:
        return None
    # 名称后依次是规格型号、单位、数量和金额，逐词剔除后剩下的就是项目名称。
    while len(words) > 1 and (words[-1] in UNITS or SPEC.match(words[-1])):
        words.pop()
    name = " ".join(words)
    # 缺少税率标记时，沿用旧票末列为税额的布局，除非末三列能核算出金额。
    if not tax and len(numbers) >= 2:
        if len(numbers) < 3 or not consistent(*numbers[-3:]):
            numbers.pop()
    quantity = price = None
    amount = numbers[-1]
    if len(numbers) >= 3 and consistent(*numbers[-3:]):
        quantity, price, amount = numbers[-3:]
    elif len(numbers) >= 2:
        price = numbers[-2]
    return {
        "name": clean(name) or None,
        "quantity": quantity,
        "unit_price": money(price) if price else None,
        "amount": money(amount) if amount else None,
    }


def parse_invoice_text(text: str):
    text = normalize(text)
    names = [clean(value) for value in NAME.findall(text)]
    tax_ids = [match.group(1) for match in TAX_ID.finditer(text)]
    number = NUMBER.search(text)
    issued = ISSUED.search(text)
    total = TOTAL.search(text)
    subtotal = SUBTOTAL.search(text)
    items = []
    for line in ITEM_LINE.finditer(text):
        item = parse_item(line.group())
        if item:
            items.append(item)
            if len(items) == MAX_ITEMS:
                break
    fields = {
        "number": number.group(1) if number else None,
        "issued_on": None,
        "buyer_name": names[0] if names else None,
        "buyer_tax_id": tax_ids[0] if tax_ids else None,
        "seller_name": names[1] if len(names) > 1 else None,
        "seller_tax_id": tax_ids[1] if len(tax_ids) > 1 else None,
        "items": items,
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
    supplied = body.model_fields_set
    for key in ("number", "issued_on", "buyer_name", "buyer_tax_id", "seller_name", "seller_tax_id"):
        if key in supplied:
            setattr(record, key, clean(getattr(body, key)))
    for key in ("amount", "tax", "total"):
        if key in supplied:
            setattr(record, key + "_cents", cents(getattr(body, key)))
    if "items" in supplied:
        record.items = [
            {"name": clean(line.name), "quantity": format(line.quantity, "f") if line.quantity is not None else None,
             "unit_price": money(line.unit_price), "amount": money(line.amount)}
            for line in body.items or []
        ]
    elif supplied & {"item_name", "unit_price"}:
        # 旧客户端只编辑第一行，保留识别出的数量、未税金额和其余项目。
        lines = record.items or []
        first = dict(lines[0]) if lines else {
            "name": None, "quantity": None, "unit_price": None, "amount": money(body.total),
        }
        if "item_name" in supplied:
            first["name"] = clean(body.item_name)
        if "unit_price" in supplied:
            first["unit_price"] = money(body.unit_price)
        record.items = [first, *lines[1:]]
    return record
