"""
آپدیت دسته‌جمعی قیمت بگ‌ها از فایل Excel.

قالب فایل (همان لیست قیمت بگ): ردیف اول گرماژها (سلول ادغام‌شده)، ردیف دوم نوع (فلت،
کف کاست، سه طرف کاست)، ستون اول سایز و ستون دوم جهت/فرم. هر خانه‌ی عدد = قیمت پایه‌ی
یک واریانت؛ خط تیره (-) یعنی آن ترکیب موجود نیست؛ خانه‌ی خالی نادیده گرفته می‌شود.

واریانت‌ها با ویژگی‌هایشان (سایز، فرم، گرماژ، نوع) پیدا می‌شوند، نه با متن SKU.

بخش اول این فایل (خواندن Excel و ساخت پلن) به Django وابسته نیست و تنها با داده‌ی ساده کار می‌کند.
"""
import re
import uuid
from dataclasses import dataclass, field
from decimal import ROUND_HALF_UP, Decimal

# slug ویژگی‌ها در دیتابیس
ATTR_SIZE, ATTR_FORM, ATTR_GRAM, ATTR_TYPE = "size", "form", "gram", "type"
KEY_SLUGS = {ATTR_SIZE, ATTR_FORM, ATTR_GRAM, ATTR_TYPE}

IN_STOCK, OUT_OF_STOCK = "in_stock", "out_of_stock"
DASH_VALUES = {"-", "–", "—", "_", "ـ", "×", "✕"}

_PERSIAN = "۰۱۲۳۴۵۶۷۸۹"
_ARABIC = "٠١٢٣٤٥٦٧٨٩"
_DIGITS = {ord(c): str(i) for i, c in enumerate(_PERSIAN)}
_DIGITS.update({ord(c): str(i) for i, c in enumerate(_ARABIC)})
_SIZE_RE = re.compile(r"(\d+)\s*[×xX*✕]\s*(\d+)")


def normalize_digits(text):
    return str(text).translate(_DIGITS)


def size_key(text):
    """'15×20' یا '15 × 20' یا '۱۵*۲۰' -> '15×20' (یا None)."""
    m = _SIZE_RE.search(normalize_digits(text))
    return f"{int(m.group(1))}×{int(m.group(2))}" if m else None


def form_kind(text, size=None):
    """جهت بگ: vertical / horizontal / square. بگ هم‌اندازه (۳۰×۳۰) همیشه square است."""
    if size:
        w, h = size.split("×")
        if w == h:
            return "square"
    t = str(text or "")
    if "افقی" in t:
        return "horizontal"
    if "عمودی" in t:
        return "vertical"
    if "مربع" in t:
        return "square"
    return None


def type_kind(text):
    t = str(text or "")
    if "سه" in t:
        return "three_side"
    if "کف" in t:
        return "bottom_gusset"
    if "فلت" in t:
        return "flat"
    return None


def gram_value(text):
    m = re.search(r"\d+", normalize_digits(text))
    return int(m.group()) if m else None


def parse_price_cell(value):
    """('price', Decimal) | ('unavailable', None) | ('empty', None) | ('error', متن خام)"""
    if value is None:
        return "empty", None
    if isinstance(value, bool):
        return "error", value
    if isinstance(value, (int, float, Decimal)):
        return ("price", Decimal(int(round(value)))) if value > 0 else ("error", value)
    text = normalize_digits(value).strip()
    if text == "":
        return "empty", None
    if text in DASH_VALUES:
        return "unavailable", None
    cleaned = re.sub(r"[,\s٬،]", "", text)
    if re.fullmatch(r"\d+(\.0+)?", cleaned):
        number = Decimal(cleaned)
        return ("price", number) if number > 0 else ("error", text)
    return "error", text


@dataclass
class Cell:
    row: int
    column: str
    size: str
    form: str
    gram: int
    type: str
    status: str  # price | unavailable
    price: Decimal | None
    label: str = ""

    @property
    def key(self):
        return (self.size, self.form, self.gram, self.type)

    @property
    def description(self):
        return f"{self.size} / {self.label} / {self.gram} گرم / {self.type}"


@dataclass
class ParseResult:
    cells: list = field(default_factory=list)
    errors: list = field(default_factory=list)  # متن‌های فارسی
    ignored_rows: int = 0


def parse_workbook(workbook):
    """workbook: شیء openpyxl (با data_only=True). فقط اولین شیت خوانده می‌شود."""
    from openpyxl.utils import get_column_letter

    ws = workbook.worksheets[0]
    result = ParseResult()

    type_row = None
    for r in range(1, min(ws.max_row, 10) + 1):
        if any(type_kind(ws.cell(r, c).value) for c in range(1, ws.max_column + 1)):
            type_row = r
            break
    if type_row is None or type_row < 2:
        result.errors.append(
            "ساختار فایل شناخته نشد: ردیف عنوان نوع بگ (فلت، کف کاست، سه طرف کاست) پیدا نشد."
        )
        return result
    gram_row = type_row - 1

    columns = []  # (index, letter, gram, type)
    current_gram = None
    for c in range(1, ws.max_column + 1):
        raw_gram = ws.cell(gram_row, c).value
        if raw_gram not in (None, ""):
            current_gram = gram_value(raw_gram)
        kind = type_kind(ws.cell(type_row, c).value)
        if kind and current_gram:
            columns.append((c, get_column_letter(c), current_gram, kind))
    if not columns:
        result.errors.append("ستون قیمت (گرماژ و نوع) در فایل پیدا نشد.")
        return result

    seen = {}
    for r in range(type_row + 1, ws.max_row + 1):
        size = size_key(ws.cell(r, 1).value) if ws.cell(r, 1).value is not None else None
        if not size:
            if any(ws.cell(r, c).value not in (None, "") for c in range(1, ws.max_column + 1)):
                result.ignored_rows += 1
            continue
        label = str(ws.cell(r, 2).value or "").strip()
        form = form_kind(label, size)
        if form is None:
            result.errors.append(f"ردیف {r}: جهت بگ «{label}» شناخته نشد.")
            continue
        for c, letter, gram, kind in columns:
            status, value = parse_price_cell(ws.cell(r, c).value)
            if status == "empty":
                continue
            if status == "error":
                result.errors.append(f"خانه {letter}{r}: مقدار «{value}» قیمت معتبر نیست.")
                continue
            cell = Cell(r, letter, size, form, gram, kind, status, value, label)
            if cell.key in seen:
                result.errors.append(
                    f"خانه {letter}{r}: ترکیب تکراری ({cell.description}) — ردیف {seen[cell.key]} هم دارد."
                )
                continue
            seen[cell.key] = r
            result.cells.append(cell)
    return result


# ---------------------------------------------------------------- پلن (بدون DB) ----

@dataclass
class VariantInfo:
    id: int
    sku: str
    stock_status: str
    tiers: list  # [(tier_id, min_quantity, max_quantity, unit_price:int)]
    attrs: dict = field(default_factory=dict)  # {slug ویژگی: متن مقدار}
    is_active: bool = True


def variant_key(attr_values):
    """attr_values: {slug_ویژگی: متن مقدار} -> کلید یا None اگر ناقص باشد."""
    size = size_key(attr_values.get(ATTR_SIZE, ""))
    if not size:
        return None
    form = form_kind(attr_values.get(ATTR_FORM, ""), size)
    gram = gram_value(attr_values.get(ATTR_GRAM, ""))
    kind = type_kind(attr_values.get(ATTR_TYPE, ""))
    if not (form and gram and kind):
        return None
    return (size, form, gram, kind)


def apply_markup(price, percent, step):
    """قیمت × (1 + درصد/100)، گردشده به نزدیک‌ترین مضرب step تومان."""
    value = Decimal(price) * (Decimal(1) + Decimal(percent) / Decimal(100))
    step = Decimal(max(int(step), 1))
    return int((value / step).quantize(Decimal(1), rounding=ROUND_HALF_UP) * step)


@dataclass
class Plan:
    token: str = field(default_factory=lambda: uuid.uuid4().hex)
    changes: list = field(default_factory=list)  # قیمت یا موجودی تغییر می‌کند
    unchanged: int = 0
    missing: list = field(default_factory=list)  # سلول‌های دارای قیمت بدون واریانت
    skipped: list = field(default_factory=list)  # واریانت‌هایی که نمی‌شود خودکار آپدیت کرد
    errors: list = field(default_factory=list)
    creations: list = field(default_factory=list)  # واریانت‌های جدیدی که ساخته می‌شوند
    cards: list = field(default_factory=list)  # تغییر قیمت «از» کارت‌های محصول

    @property
    def price_changes(self):
        return [c for c in self.changes if c["new"] is not None and c["new"] != c["old"]]

    @property
    def stock_changes(self):
        return [c for c in self.changes if c.get("stock_new")]

    def as_session(self):
        return {
            "token": self.token, "changes": self.changes, "unchanged": self.unchanged,
            "missing": self.missing, "skipped": self.skipped, "errors": self.errors,
            "creations": self.creations, "cards": self.cards,
        }

    @classmethod
    def from_session(cls, data):
        return cls(**data)


def build_plan(parsed, variants, percent=0, step=50, sync_stock=False, min_quantity=1000,
               create_missing=False):
    """variants: dict کلید -> VariantInfo (یا لیستی از آن‌ها اگر کلید تکراری باشد)."""
    plan = Plan(errors=list(parsed.errors))
    for cell in parsed.cells:
        found = variants.get(cell.key)
        if found is None:
            if cell.status == "price":
                record = {"cell": f"{cell.column}{cell.row}", "text": cell.description,
                          "price": int(cell.price)}
                if create_missing:
                    plan.creations.append({
                        **record, "key": list(cell.key), "sku": make_sku(cell.key),
                        "new": apply_markup(cell.price, percent, step), "min_quantity": min_quantity,
                    })
                else:
                    plan.missing.append(record)
            continue
        if isinstance(found, list):
            plan.errors.append(f"خانه {cell.column}{cell.row}: چند واریانت با مشخصات ({cell.description}) هست.")
            continue
        v = found
        entry = {"variant_id": v.id, "sku": v.sku, "tier_id": None, "old": None, "new": None,
                 "stock_old": None, "stock_new": None, "cell": f"{cell.column}{cell.row}"}

        if cell.status == "unavailable":
            if sync_stock and v.stock_status == IN_STOCK:
                entry.update(stock_old=v.stock_status, stock_new=OUT_OF_STOCK)
                plan.changes.append(entry)
            else:
                plan.unchanged += 1
            continue

        new_price = apply_markup(cell.price, percent, step)
        tiers = v.tiers
        if len(tiers) > 1:
            plan.skipped.append({"sku": v.sku, "reason": f"{len(tiers)} پله قیمت دارد؛ خودکار آپدیت نمی‌شود"})
            continue
        if len(tiers) == 1:
            entry.update(tier_id=tiers[0][0], old=tiers[0][3])
        else:
            entry.update(tier_id=None, old=None, min_quantity=min_quantity)  # پله‌ی جدید
        entry["new"] = new_price
        if sync_stock and v.stock_status == OUT_OF_STOCK:
            entry.update(stock_old=v.stock_status, stock_new=IN_STOCK)

        if entry["new"] == entry["old"] and not entry["stock_new"]:
            plan.unchanged += 1
        else:
            plan.changes.append(entry)
    return plan


_FORM_CODE = {"vertical": "ma", "horizontal": "mo", "square": "m"}
_TYPE_CODE = {"flat": "flat", "bottom_gusset": "kaf", "three_side": "3kaset"}
_FORM_LABEL = {"vertical": "عمودی", "horizontal": "افقی", "square": "مربعی"}
_TYPE_LABEL = {"flat": "فلت", "bottom_gusset": "کف کاست", "three_side": "سه طرف کاست"}
# کلید filter_data کارت‌ها (نام فارسی) -> slug ویژگی
FILTER_SLUGS = {"شکل": ATTR_FORM, "فرم": ATTR_FORM, "نوع": ATTR_TYPE, "گرماژ": ATTR_GRAM,
                "اندازه": ATTR_SIZE, "سایز": ATTR_SIZE}


def make_sku(key):
    """همان الگوی SKU فعلی بگ‌ها: bgf-ma-15*20-flat-40gram"""
    size, form, gram, kind = key
    width, height = size.split("×")
    return f"bgf-{_FORM_CODE[form]}-{width}*{height}-{_TYPE_CODE[kind]}-{gram}gram"


def card_matches(filter_data, attrs):
    """کارت وقتی واریانتی را شامل می‌شود که همه‌ی شرط‌های filter_data را داشته باشد."""
    for key, wanted in (filter_data or {}).items():
        slug = FILTER_SLUGS.get(str(key).strip())
        if slug is None:
            return False  # کلید ناشناخته؛ حدس نمی‌زنیم
        values = wanted if isinstance(wanted, list) else [wanted]
        if str(attrs.get(slug, "")).strip() not in [str(v).strip() for v in values]:
            return False
    return True


def compute_card_prices(cards, rows):
    """
    rows: [{attrs, price, available}]. قیمت «از» هر کارت = ارزان‌ترین قیمت پایه‌ی واریانت‌های
    فعال و موجودِ مربوط به همان کارت. اگر هیچ واریانت موجودی نباشد new=None (دست نمی‌زنیم).
    """
    result = []
    for card in cards:
        prices = [r["price"] for r in rows
                  if r["available"] and r["price"] is not None and card_matches(card.filter_data, r["attrs"])]
        result.append({
            "card_id": card.id, "name": card.name,
            "old": int(card.price_from) if card.price_from is not None else None,
            "new": min(prices) if prices else None,
        })
    return result


def _flatten(variants):
    for found in variants.values():
        yield from (found if isinstance(found, list) else [found])


def rows_from_variants(variants):
    return [{"attrs": v.attrs, "price": min((t[3] for t in v.tiers), default=None),
             "available": v.is_active and v.stock_status == IN_STOCK} for v in _flatten(variants)]


def preview_rows(variants, plan):
    """وضعیت واریانت‌ها بعد از اعمال پلن (بدون نوشتن در دیتابیس)."""
    changed = {c["variant_id"]: c for c in plan.changes}
    rows = []
    for v in _flatten(variants):
        price = min((t[3] for t in v.tiers), default=None)
        stock = v.stock_status
        change = changed.get(v.id)
        if change:
            if change["new"] is not None:
                price = change["new"]
            if change.get("stock_new"):
                stock = change["stock_new"]
        rows.append({"attrs": v.attrs, "price": price, "available": v.is_active and stock == IN_STOCK})
    for c in plan.creations:
        rows.append({"attrs": c.get("attrs", {}), "price": c["new"], "available": True})
    return rows


# ----------------------------------------------------------------- بخش Django ----

def _value_index():
    """مقدارهای ویژگی‌های سایز/فرم/گرماژ/نوع: {slug: [AttributeValue]}"""
    from catalog.models import AttributeValue

    index = {slug: [] for slug in KEY_SLUGS}
    for av in AttributeValue.objects.filter(attribute__slug__in=KEY_SLUGS).select_related("attribute"):
        index[av.attribute.slug].append(av)
    return index


def _resolve_values(index, key):
    """مقدارهای ویژگی (AttributeValue) یک واریانت جدید را پیدا می‌کند؛ ValueError اگر تعریف نشده باشند."""
    size, form, gram, kind = key

    def pick(slug, predicate, label):
        for av in index[slug]:
            if predicate(av.value):
                return av
        raise ValueError(f"مقدار «{label}» در ویژگی‌های محصول تعریف نشده است")

    return [
        pick(ATTR_SIZE, lambda t: size_key(t) == size, size),
        pick(ATTR_FORM, lambda t: form_kind(t) == form, _FORM_LABEL[form]),
        pick(ATTR_GRAM, lambda t: gram_value(t) == gram, f"{gram} گرم"),
        pick(ATTR_TYPE, lambda t: type_kind(t) == kind, _TYPE_LABEL[kind]),
    ]


def finalize_creations(plan, product):
    """
    کاندیداهای ساخت واریانت را با دیتابیس تطبیق می‌دهد: آن‌هایی که مقدار ویژگی‌شان تعریف
    نشده به لیست «ساخته نمی‌شوند» برمی‌گردند؛ SKU تکراری یکتا می‌شود.
    """
    from catalog.models import ProductVariant

    index = _value_index()
    existing = set(ProductVariant.objects.values_list("sku", flat=True))
    ok = []
    for c in plan.creations:
        try:
            objs = _resolve_values(index, tuple(c["key"]))
        except ValueError as exc:
            plan.missing.append({"cell": c["cell"], "text": c["text"], "price": c["price"], "reason": str(exc)})
            continue
        sku, n = c["sku"], 2
        while sku in existing:
            sku = f"{c['sku']}-{n}"
            n += 1
        existing.add(sku)
        c["sku"] = sku
        c["attrs"] = {av.attribute.slug: av.value for av in objs}
        ok.append(c)
    plan.creations = ok


def preview_card_updates(product, plan, variants):
    """تغییر قیمت «از» کارت‌ها را بعد از اعمال پلن پیش‌بینی می‌کند."""
    from catalog.models import ProductCard

    if not product or not product.category_id:
        return []
    cards = list(ProductCard.objects.filter(category_id=product.category_id, is_active=True))
    updates = compute_card_prices(cards, preview_rows(variants, plan))
    return [u for u in updates if u["new"] is not None and u["new"] != u["old"]]


def refresh_cards(product):
    """قیمت «از» کارت‌های محصول را از وضعیت فعلی دیتابیس دوباره حساب می‌کند."""
    from catalog.models import ProductCard

    if not product or not product.category_id:
        return []
    cards = list(ProductCard.objects.filter(category_id=product.category_id, is_active=True))
    entries = []
    for u in compute_card_prices(cards, rows_from_variants(load_variants(product))):
        if u["new"] is None or u["new"] == u["old"]:
            continue
        ProductCard.objects.filter(pk=u["card_id"]).update(price_from=u["new"])
        entries.append({"kind": "card", "card_id": u["card_id"], "name": u["name"],
                        "old": u["old"], "new": u["new"]})
    return entries


def load_variants(product):
    """واریانت‌های یک محصول را به‌صورت {کلید: VariantInfo} برمی‌گرداند."""
    index = {}
    qs = product.variants.prefetch_related("attribute_values__attribute", "price_tiers")
    for variant in qs:
        values = {av.attribute.slug: av.value for av in variant.attribute_values.all()}
        key = variant_key(values)
        if key is None:
            continue
        info = VariantInfo(
            id=variant.id, sku=variant.sku, stock_status=variant.stock_status,
            tiers=[(t.id, t.min_quantity, t.max_quantity, int(t.unit_price))
                   for t in sorted(variant.price_tiers.all(), key=lambda t: t.min_quantity)],
            attrs=values, is_active=variant.is_active,
        )
        if key in index:
            existing = index[key]
            index[key] = (existing if isinstance(existing, list) else [existing]) + [info]
        else:
            index[key] = info
    return index


def parse_file(uploaded_file):
    from openpyxl import load_workbook

    uploaded_file.seek(0)
    workbook = load_workbook(uploaded_file, data_only=True)
    return parse_workbook(workbook)


def apply_plan(plan, *, user=None, product=None, filename="", percent=0, step=50,
               sync_stock=False, update_cards=False, backup_file=""):
    """پلن را در یک تراکنش اعمال و لاگ می‌سازد."""
    from io import StringIO

    from django.core.management import call_command
    from django.db import transaction

    from .models import PriceImportLog, PriceTier
    from catalog.models import ProductVariant

    with transaction.atomic():
        for change in plan.changes:
            if change["new"] is not None:
                if change["tier_id"]:
                    PriceTier.objects.filter(pk=change["tier_id"]).update(unit_price=change["new"])
                else:
                    tier = PriceTier.objects.create(
                        variant_id=change["variant_id"],
                        min_quantity=change.get("min_quantity", 1000),
                        max_quantity=None, unit_price=change["new"],
                    )
                    change["tier_id"] = tier.id
            if change.get("stock_new"):
                ProductVariant.objects.filter(pk=change["variant_id"]).update(
                    stock_status=change["stock_new"])

        created = []
        if plan.creations and product:
            index = _value_index()
            template = product.variants.order_by("id").first()
            extra_values = [
                av for av in template.attribute_values.select_related("attribute")
                if av.attribute.slug not in KEY_SLUGS
            ] if template else []  # مثلاً «جنس: پارچه» از یک واریانت موجود کپی می‌شود
            for c in plan.creations:
                values = _resolve_values(index, tuple(c["key"]))
                variant = ProductVariant.objects.create(
                    product=product, sku=c["sku"], stock_status=IN_STOCK, is_active=True,
                    is_designable=template.is_designable if template else False,
                    is_listed=template.is_listed if template else False,
                )
                variant.attribute_values.add(*values, *extra_values)
                tier = PriceTier.objects.create(
                    variant=variant, min_quantity=c["min_quantity"], max_quantity=None,
                    unit_price=c["new"])
                created.append({"kind": "created", "variant_id": variant.id, "sku": variant.sku,
                                "tier_id": tier.id, "old": None, "new": c["new"],
                                "stock_old": None, "stock_new": None, "cell": c["cell"]})
            try:  # گروه‌های آپشن (چاپ، دسته، تعداد رنگ) برای واریانت‌های جدید
                call_command("add_bag_options", stdout=StringIO())
            except Exception:  # noqa: BLE001 - نبودن آپشن نباید ثبت قیمت را خراب کند
                pass

        card_entries = refresh_cards(product) if update_cards else []
        return PriceImportLog.objects.create(
            user=user, product=product, filename=filename[:255], percent=percent,
            rounding_step=step, sync_stock=sync_stock,
            updated_count=len(plan.changes) + len(created),
            changes=list(plan.changes) + created + card_entries,
            backup_file=backup_file[:255],
        )


def rollback_log(log):
    """قیمت‌ها و موجودی را به قبل از آن آپلود برمی‌گرداند. تعداد برگشت‌خورده و ردشده را می‌دهد."""
    from django.db import transaction

    from .models import PriceTier
    from catalog.models import ProductCard, ProductVariant

    restored = skipped = 0
    with transaction.atomic():
        for change in log.changes:
            kind = change.get("kind")
            if kind == "card":
                card = ProductCard.objects.filter(pk=change["card_id"]).first()
                if card and card.price_from is not None and int(card.price_from) == change["new"]:
                    ProductCard.objects.filter(pk=card.pk).update(price_from=change["old"])
                    restored += 1
                else:
                    skipped += 1
                continue
            if kind == "created":
                # واریانت ساخته‌شده حذف نمی‌شود (ممکن است سفارش داشته باشد)؛ غیرفعال و ناموجود می‌شود
                ProductVariant.objects.filter(pk=change["variant_id"]).update(
                    is_active=False, stock_status=OUT_OF_STOCK)
                restored += 1
                continue
            tier_id = change.get("tier_id")
            if change["new"] is not None and tier_id:
                tier = PriceTier.objects.filter(pk=tier_id).first()
                if tier is None or int(tier.unit_price) != change["new"]:
                    skipped += 1  # بعد از آپلود دستی تغییر کرده؛ دست نمی‌زنیم
                    continue
                if change["old"] is None:
                    tier.delete()  # پله‌ای که خود آپلود ساخته بود
                else:
                    PriceTier.objects.filter(pk=tier_id).update(unit_price=change["old"])
            if change.get("stock_old"):
                ProductVariant.objects.filter(pk=change["variant_id"]).update(
                    stock_status=change["stock_old"])
            restored += 1
        log.rolled_back = True
        log.save(update_fields=["rolled_back"])
    return restored, skipped
