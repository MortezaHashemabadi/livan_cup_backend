import io

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse
from openpyxl import Workbook, load_workbook

from accounts.models import User
from catalog.models import (
    Attribute, AttributeValue, Category, CategoryAttribute, Product, ProductCard, ProductVariant,
    StockStatus,
)
from . import price_import
from .models import PriceImportLog, PriceTier

ROWS = [
    ["15×20", "عمودی (دسته بالا)", 5300, 6100, 7500, 8500, "-"],
    ["30×30", "عمودی (دسته بالا)", "۹٬۵۰۰", 10750, 12950, 14650, 21750],
    ["35×45", "افقی (دسته بغل)", 15650, 17500, 21000, 24150, 31800],
]


def make_workbook_bytes(rows=ROWS):
    """همان قالب فایل لیست قیمت: ردیف ۱ گرماژ (ادغام‌شده)، ردیف ۲ نوع، از ردیف ۳ داده."""
    wb = Workbook()
    ws = wb.active
    ws["A1"] = "مشخصات"
    ws.merge_cells("A1:B1")
    ws["C1"] = "۴۰ گرم"
    ws.merge_cells("C1:D1")
    ws["E1"] = "۶۰ گرم"
    ws.merge_cells("E1:G1")
    headers = ["اندازه", "فرم (جهت)", "فلت", "کف کاست", "فلت", "کف کاست", "سه طرف کاست"]
    for column, header in enumerate(headers, 1):
        ws.cell(2, column, header)
    for row_number, row in enumerate(rows, 3):
        for column, value in enumerate(row, 1):
            ws.cell(row_number, column, value)
    buffer = io.BytesIO()
    wb.save(buffer)
    return buffer.getvalue()


def parse(rows=ROWS):
    return price_import.parse_workbook(load_workbook(io.BytesIO(make_workbook_bytes(rows)), data_only=True))


@pytest.fixture
def bag_product(db):
    category = Category.objects.create(name="بگ پارچه‌ای آپلود قیمت")
    attrs = {}
    for slug, name in (("size", "سایز"), ("form", "فرم"), ("gram", "گرماژ"), ("type", "نوع")):
        attr = Attribute.objects.create(name=name, slug=slug)
        CategoryAttribute.objects.create(
            category=category, attribute=attr, is_required=True, allow_multiple_values=False)
        attrs[slug] = attr
    product = Product.objects.create(category=category, name="بگ آپلود قیمت")
    product.attrs = attrs
    return product


def make_variant(product, sku, size, form, gram, type_, price, extra_tiers=(), stock=StockStatus.IN_STOCK):
    variant = ProductVariant.objects.create(product=product, sku=sku, stock_status=stock)
    values = [
        AttributeValue.objects.get_or_create(attribute=product.attrs[slug], value=text)[0]
        for slug, text in (("size", size), ("form", form), ("gram", gram), ("type", type_))
    ]
    variant.attribute_values.add(*values)
    PriceTier.objects.create(
        variant=variant, min_quantity=1000, max_quantity=4999 if extra_tiers else None, unit_price=price)
    for min_q, max_q, tier_price in extra_tiers:
        PriceTier.objects.create(variant=variant, min_quantity=min_q, max_quantity=max_q, unit_price=tier_price)
    return variant


def two_variants(product):
    v1 = make_variant(product, "A1", "15 × 20", "مستطیلی عمودی", "40 گرم", "فلت", 4200)
    v2 = make_variant(product, "A2", "30 × 30", "مربعی", "60 گرم", "کف کاست", 9000)
    return v1, v2


# ----------------------------------------------------------- خواندن Excel (بدون DB) ----

def test_parse_reads_persian_digits_dashes_and_merged_headers():
    parsed = parse()
    assert parsed.errors == []
    assert len(parsed.cells) == 15
    assert sum(c.status == "price" for c in parsed.cells) == 14
    assert sum(c.status == "unavailable" for c in parsed.cells) == 1  # خط تیره
    by_key = {c.key: c for c in parsed.cells}
    assert by_key[("30×30", "square", 40, "flat")].price == 9500  # ۹٬۵۰۰
    assert by_key[("15×20", "vertical", 60, "bottom_gusset")].price == 8500
    assert by_key[("35×45", "horizontal", 60, "three_side")].price == 31800


def test_parse_reports_invalid_cells_and_unknown_layout():
    bad = parse([["15×20", "عمودی (دسته بالا)", "abc", 6100, 7500, 8500, "-"]])
    assert any("C3" in e for e in bad.errors)

    wb = Workbook()
    wb.active["A1"] = "چیز دیگری"
    unknown = price_import.parse_workbook(wb)
    assert unknown.errors and not unknown.cells


def test_markup_rounds_to_step():
    assert price_import.apply_markup(5300, 10, 50) == 5850   # 5830 -> 5850
    assert price_import.apply_markup(8050, 7.5, 50) == 8650  # 8653.75 -> 8650
    assert price_import.apply_markup(5300, 0, 50) == 5300
    assert price_import.apply_markup(5300, -10, 50) == 4750
    assert price_import.apply_markup(5300, 10, 1) == 5830


# ---------------------------------------------------------------- پلن و اعمال (DB) ----

@pytest.mark.django_db
def test_plan_matches_variants_by_attributes_not_sku(bag_product):
    two_variants(bag_product)
    plan = price_import.build_plan(
        parse(), price_import.load_variants(bag_product), percent=10, step=50)

    assert {c["sku"]: c["new"] for c in plan.changes} == {"A1": 5850, "A2": 16100}
    assert {c["sku"]: c["old"] for c in plan.changes} == {"A1": 4200, "A2": 9000}
    assert len(plan.missing) == 12  # خانه‌های دارای قیمت که واریانت ندارند
    assert plan.errors == []


@pytest.mark.django_db
def test_apply_then_rollback_restores_old_prices(bag_product):
    v1, v2 = two_variants(bag_product)
    plan = price_import.build_plan(parse(), price_import.load_variants(bag_product), percent=0)
    log = price_import.apply_plan(plan, product=bag_product, filename="list.xlsx", percent=0, step=50)

    assert PriceTier.objects.get(variant=v1).unit_price == 5300
    assert PriceTier.objects.get(variant=v2).unit_price == 14650
    assert log.updated_count == 2 and PriceImportLog.objects.count() == 1

    # قیمت v2 بعد از آپلود دستی عوض شده؛ برگشت نباید آن را خراب کند
    PriceTier.objects.filter(variant=v2).update(unit_price=1)
    restored, skipped = price_import.rollback_log(log)
    assert (restored, skipped) == (1, 1)
    assert PriceTier.objects.get(variant=v1).unit_price == 4200
    assert PriceTier.objects.get(variant=v2).unit_price == 1
    log.refresh_from_db()
    assert log.rolled_back is True


@pytest.mark.django_db
def test_unchanged_prices_are_not_rewritten(bag_product):
    make_variant(bag_product, "A1", "15 × 20", "مستطیلی عمودی", "40 گرم", "فلت", 5300)
    plan = price_import.build_plan(parse(), price_import.load_variants(bag_product), percent=0)
    assert plan.changes == [] and plan.unchanged == 1


@pytest.mark.django_db
def test_variant_with_several_price_tiers_is_skipped(bag_product):
    make_variant(bag_product, "MULTI", "15 × 20", "مستطیلی عمودی", "40 گرم", "فلت", 4200,
                 extra_tiers=[(5000, None, 4000)])
    plan = price_import.build_plan(parse(), price_import.load_variants(bag_product))
    assert plan.changes == []
    assert [s["sku"] for s in plan.skipped] == ["MULTI"]


@pytest.mark.django_db
def test_variant_without_tier_gets_one_with_given_minimum(bag_product):
    variant = make_variant(bag_product, "A1", "15 × 20", "مستطیلی عمودی", "40 گرم", "فلت", 4200)
    variant.price_tiers.all().delete()
    plan = price_import.build_plan(
        parse(), price_import.load_variants(bag_product), min_quantity=500)
    price_import.apply_plan(plan, product=bag_product, filename="x.xlsx")
    tier = variant.price_tiers.get()
    assert (tier.min_quantity, tier.max_quantity, tier.unit_price) == (500, None, 5300)


@pytest.mark.django_db
def test_sync_stock_follows_dashes_and_prices(bag_product):
    # خط تیره در فایل (15×20 سه‌طرف‌کاست ۶۰ گرم) + واریانت موجود -> ناموجود
    dashed = make_variant(bag_product, "DASH", "15 × 20", "مستطیلی عمودی", "60 گرم", "سه طرف کاست", 1000)
    # قیمت‌دار در فایل + واریانت ناموجود -> موجود
    revived = make_variant(bag_product, "BACK", "15 × 20", "مستطیلی عمودی", "40 گرم", "فلت", 4200,
                           stock=StockStatus.OUT_OF_STOCK)

    off = price_import.build_plan(parse(), price_import.load_variants(bag_product), sync_stock=False)
    assert off.stock_changes == []

    plan = price_import.build_plan(parse(), price_import.load_variants(bag_product), sync_stock=True)
    assert {c["sku"] for c in plan.stock_changes} == {"DASH", "BACK"}
    log = price_import.apply_plan(plan, product=bag_product, filename="x.xlsx", sync_stock=True)
    dashed.refresh_from_db()
    revived.refresh_from_db()
    assert dashed.stock_status == StockStatus.OUT_OF_STOCK
    assert revived.stock_status == StockStatus.IN_STOCK

    price_import.rollback_log(log)
    dashed.refresh_from_db()
    revived.refresh_from_db()
    assert dashed.stock_status == StockStatus.IN_STOCK
    assert revived.stock_status == StockStatus.OUT_OF_STOCK


# ------------------------------------------------------------------ صفحه‌ی ادمین ----

@pytest.mark.django_db
def test_admin_upload_preview_and_confirm_flow(client, bag_product, settings, tmp_path):
    settings.PRICE_IMPORT_BACKUP_DIR = tmp_path
    v1, _ = two_variants(bag_product)
    admin_user = User.objects.create_superuser(phone="09120000001", password="pass12345")
    client.force_login(admin_user)

    upload_url = reverse("admin:pricing_priceimportlog_upload")
    assert client.get(upload_url).status_code == 200

    file = SimpleUploadedFile(
        "list.xlsx", make_workbook_bytes(),
        content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
    response = client.post(upload_url, {
        "file": file, "product": bag_product.pk, "percent": "10",
        "rounding_step": "50", "min_quantity": "1000",
    })
    assert response.status_code == 200
    plan = response.context_data["plan"]
    assert {c["sku"]: c["new"] for c in plan.changes} == {"A1": 5850, "A2": 16100}
    assert PriceTier.objects.get(variant=v1).unit_price == 4200  # پیش‌نمایش چیزی را عوض نمی‌کند

    confirm_url = reverse("admin:pricing_priceimportlog_confirm")
    bad = client.post(confirm_url, {"token": "wrong"})
    assert bad.status_code == 302
    assert PriceTier.objects.get(variant=v1).unit_price == 4200

    token = client.session["price_import_plan"]["token"]
    response = client.post(confirm_url, {"token": token})
    assert response.status_code == 302
    assert PriceTier.objects.get(variant=v1).unit_price == 5850
    log = PriceImportLog.objects.get()
    assert log.user == admin_user and float(log.percent) == 10.0 and log.updated_count == 2
    assert "price_import_plan" not in client.session


@pytest.mark.django_db
def test_admin_rejects_non_xlsx_and_requires_login(client, bag_product):
    assert client.get(reverse("admin:pricing_priceimportlog_upload")).status_code == 302  # به لاگین

    admin_user = User.objects.create_superuser(phone="09120000002", password="pass12345")
    client.force_login(admin_user)
    response = client.post(reverse("admin:pricing_priceimportlog_upload"), {
        "file": SimpleUploadedFile("list.xls", b"x"), "product": bag_product.pk,
        "rounding_step": "50", "min_quantity": "1000",
    })
    assert response.status_code == 200
    assert "file" in response.context_data["form"].errors


# ------------------------------------------------- ساخت واریانت جدید و قیمت «از» کارت‌ها ----

def test_make_sku_follows_existing_pattern():
    assert price_import.make_sku(("15×20", "vertical", 40, "flat")) == "bgf-ma-15*20-flat-40gram"
    assert price_import.make_sku(("35×45", "horizontal", 60, "bottom_gusset")) == "bgf-mo-35*45-kaf-60gram"
    assert price_import.make_sku(("30×30", "square", 90, "three_side")) == "bgf-m-30*30-3kaset-90gram"


def test_card_matches_uses_shape_and_type_filters():
    attrs = {"form": "مستطیلی عمودی", "type": "فلت", "gram": "40 گرم", "size": "15 × 20"}
    assert price_import.card_matches({"شکل": "مستطیلی عمودی", "نوع": ["فلت", "کف کاست"]}, attrs)
    assert not price_import.card_matches({"شکل": "مربعی"}, attrs)
    assert not price_import.card_matches({"کلید ناشناخته": "x"}, attrs)  # حدس نمی‌زنیم
    assert price_import.card_matches({}, attrs)


@pytest.mark.django_db
def test_create_missing_variants_then_rollback_deactivates_them(bag_product):
    a1 = make_variant(bag_product, "A1", "15 × 20", "مستطیلی عمودی", "40 گرم", "فلت", 4200)
    # مقدارهای ویژگی تعریف شده‌اند ولی واریانتی ندارند (مثل سایز ۳۵×۴۵)
    for slug, texts in (("size", ["35 × 45"]), ("form", ["مستطیلی افقی"]), ("gram", ["60 گرم"]),
                        ("type", ["کف کاست", "سه طرف کاست"])):
        for text in texts:
            AttributeValue.objects.get_or_create(attribute=bag_product.attrs[slug], value=text)

    variants = price_import.load_variants(bag_product)
    plan = price_import.build_plan(parse(), variants, create_missing=True)
    price_import.finalize_creations(plan, bag_product)

    assert len(plan.creations) == 8      # ۳ خانه‌ی ۱۵×۲۰ + ۵ خانه‌ی ۳۵×۴۵
    assert len(plan.missing) == 5        # ۳۰×۳۰ مربعی: مقدار ویژگی‌اش تعریف نشده
    assert all("reason" in m for m in plan.missing)

    log = price_import.apply_plan(plan, product=bag_product, filename="x.xlsx")
    created = ProductVariant.objects.get(sku="bgf-mo-35*45-flat-40gram")
    assert created.is_active and created.stock_status == StockStatus.IN_STOCK
    assert created.attribute_values.count() == 4
    tier = created.price_tiers.get()
    assert (tier.min_quantity, tier.max_quantity, tier.unit_price) == (1000, None, 15650)
    assert created.option_groups.count() == 3  # add_bag_options برایش اجرا شده
    assert log.updated_count == 1 + 8  # A1 آپدیت + ۸ واریانت جدید

    price_import.rollback_log(log)
    created.refresh_from_db()
    assert not created.is_active and created.stock_status == StockStatus.OUT_OF_STOCK
    assert PriceTier.objects.get(variant=a1).unit_price == 4200


@pytest.mark.django_db
def test_card_price_from_follows_cheapest_available_variant_and_rolls_back(bag_product):
    v1 = make_variant(bag_product, "A1", "15 × 20", "مستطیلی عمودی", "40 گرم", "فلت", 4200)       # فایل: 5300
    make_variant(bag_product, "A3", "15 × 20", "مستطیلی عمودی", "40 گرم", "کف کاست", 9000)      # فایل: 6100
    make_variant(bag_product, "A2", "30 × 30", "مربعی", "60 گرم", "کف کاست", 9000)              # فایل: 14650
    all_types = ["فلت", "کف کاست", "سه طرف کاست"]
    common = dict(link="/x", primary_image="cards/a.png", category=bag_product.category)
    card_v = ProductCard.objects.create(
        name="عمودی", filter_data={"شکل": "مستطیلی عمودی", "نوع": all_types}, price_from=3850, **common)
    card_s = ProductCard.objects.create(name="مربعی", filter_data={"شکل": "مربعی"}, price_from=7250, **common)
    other = ProductCard.objects.create(
        name="دسته دیگر", link="/y", primary_image="cards/b.png",
        category=Category.objects.create(name="دسته‌ی دیگر"), price_from=111)

    variants = price_import.load_variants(bag_product)
    plan = price_import.build_plan(parse(), variants, percent=0)
    plan.cards = price_import.preview_card_updates(bag_product, plan, variants)
    assert {c["name"]: c["new"] for c in plan.cards} == {"عمودی": 5300, "مربعی": 14650}

    log = price_import.apply_plan(plan, product=bag_product, update_cards=True)
    for card, expected in ((card_v, 5300), (card_s, 14650), (other, 111)):
        card.refresh_from_db()
        assert card.price_from == expected

    # واریانت ارزان‌تر ناموجود شد: قیمت «از» به ارزان‌ترین واریانت موجود می‌رود
    ProductVariant.objects.filter(pk=v1.pk).update(stock_status=StockStatus.OUT_OF_STOCK)
    price_import.refresh_cards(bag_product)
    card_v.refresh_from_db()
    assert card_v.price_from == 6100

    # برگشت: کارتی که بعداً تغییر کرده دست نمی‌خورد، کارت دیگر به قبل برمی‌گردد
    price_import.rollback_log(log)
    card_v.refresh_from_db()
    card_s.refresh_from_db()
    assert card_v.price_from == 6100
    assert card_s.price_from == 7250


# ------------------------------------------- بکاپ کامل سیستم قبل از اکسل و بازگردانی یک‌کلیکی ----

@pytest.mark.django_db(transaction=True)
def test_confirm_creates_full_backup_and_one_click_restore_reverts_system(
    client, bag_product, settings, tmp_path
):
    from . import system_backup

    settings.PRICE_IMPORT_BACKUP_DIR = tmp_path
    v1 = make_variant(bag_product, "A1", "15 × 20", "مستطیلی عمودی", "40 گرم", "فلت", 4200)
    for slug, texts in (("size", ["35 × 45"]), ("form", ["مستطیلی افقی"]), ("gram", ["60 گرم"]),
                        ("type", ["کف کاست", "سه طرف کاست"])):
        for text in texts:
            AttributeValue.objects.get_or_create(attribute=bag_product.attrs[slug], value=text)
    card = ProductCard.objects.create(
        name="عمودی", filter_data={"شکل": "مستطیلی عمودی"},
        link="/x", primary_image="cards/a.png", category=bag_product.category, price_from=3850,
    )
    Category.objects.create(name="دسته‌ی قبل از اکسل")

    admin_user = User.objects.create_superuser(phone="09120000003", password="pass12345")
    client.force_login(admin_user)

    upload_url = reverse("admin:pricing_priceimportlog_upload")
    file = SimpleUploadedFile(
        "list.xlsx", make_workbook_bytes(),
        content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    )
    preview_res = client.post(upload_url, {
        "file": file, "product": bag_product.pk, "percent": "0",
        "rounding_step": "50", "min_quantity": "1000",
        "create_missing": "on", "update_cards": "on",
    })
    assert preview_res.status_code == 200

    token = client.session["price_import_plan"]["token"]
    confirm_res = client.post(reverse("admin:pricing_priceimportlog_confirm"), {"token": token})
    assert confirm_res.status_code == 302

    log = PriceImportLog.objects.get()
    assert log.backup_file and system_backup.backup_exists(log.backup_file)
    assert PriceTier.objects.get(variant=v1).unit_price == 5300
    assert ProductVariant.objects.filter(sku="bgf-mo-35*45-flat-40gram").exists()
    card.refresh_from_db()
    assert card.price_from == 5300

    # تغییری نامربوط بعد از اکسل هم باید با بازگردانی کامل به عقب برگردد
    Category.objects.create(name="دسته‌ی بعد از اکسل")

    detail_res = client.get(reverse("admin:pricing_priceimportlog_change", args=[log.pk]))
    assert detail_res.status_code == 200
    assert log.backup_file.encode() in detail_res.content

    restore_res = client.post(
        reverse("admin:pricing_priceimportlog_restore"),
        {"backup_file": log.backup_file},
    )
    assert restore_res.status_code == 302
    assert restore_res["Location"].endswith(reverse("admin:pricing_priceimportlog_changelist"))

    assert PriceTier.objects.get(variant=v1).unit_price == 4200
    assert not ProductVariant.objects.filter(sku="bgf-mo-35*45-flat-40gram").exists()
    card.refresh_from_db()
    assert card.price_from == 3850
    assert Category.objects.filter(name="دسته‌ی قبل از اکسل").exists()
    assert not Category.objects.filter(name="دسته‌ی بعد از اکسل").exists()
    assert PriceImportLog.objects.count() == 0

    backups = system_backup.list_backups()
    assert any(b["kind"] == "pre_import" and b["name"] == log.backup_file for b in backups)
    assert any(b["kind"] == "pre_restore" for b in backups)

    changelist_res = client.get(reverse("admin:pricing_priceimportlog_changelist"))
    assert changelist_res.status_code == 200
    assert log.backup_file.encode() in changelist_res.content


@pytest.mark.django_db
def test_backup_failure_aborts_confirm_without_changing_prices(
    client, bag_product, monkeypatch
):
    from . import system_backup

    v1, _ = two_variants(bag_product)
    admin_user = User.objects.create_superuser(phone="09120000004", password="pass12345")
    client.force_login(admin_user)

    file = SimpleUploadedFile(
        "list.xlsx", make_workbook_bytes(),
        content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    )
    client.post(reverse("admin:pricing_priceimportlog_upload"), {
        "file": file, "product": bag_product.pk, "percent": "0",
        "rounding_step": "50", "min_quantity": "1000",
    })
    token = client.session["price_import_plan"]["token"]

    def fail_backup(**kwargs):
        raise RuntimeError("disk full")

    monkeypatch.setattr(system_backup, "create_backup", fail_backup)
    res = client.post(reverse("admin:pricing_priceimportlog_confirm"), {"token": token})
    assert res.status_code == 302
    assert PriceTier.objects.get(variant=v1).unit_price == 4200
    assert PriceImportLog.objects.count() == 0


@pytest.mark.django_db
def test_backup_download_and_restore_security(client, bag_product, settings, tmp_path):
    from . import system_backup

    settings.PRICE_IMPORT_BACKUP_DIR = tmp_path
    name = system_backup.create_backup(kind="pre_import", filename="test.xlsx")

    # کاربر بدون دسترسی اجازه ندارد
    normal_user = User.objects.create_user(phone="09120000005", password="pass12345")
    client.force_login(normal_user)
    assert client.post(
        reverse("admin:pricing_priceimportlog_restore"), {"backup_file": name}
    ).status_code in (302, 403)

    staff_no_perm = User.objects.create_user(phone="09120000006", password="pass12345", is_staff=True)
    client.force_login(staff_no_perm)
    assert client.post(
        reverse("admin:pricing_priceimportlog_restore"), {"backup_file": name}
    ).status_code == 403
    assert client.get(
        reverse("admin:pricing_priceimportlog_download_backup", args=[name])
    ).status_code == 403

    admin_user = User.objects.create_superuser(phone="09120000007", password="pass12345")
    client.force_login(admin_user)
    dl_ok = client.get(reverse("admin:pricing_priceimportlog_download_backup", args=[name]))
    assert dl_ok.status_code == 200
    assert b"".join(dl_ok.streaming_content).startswith(b"SQLite format 3\x00")
    dl_ok.close()

    assert client.get(
        reverse("admin:pricing_priceimportlog_download_backup", args=["missing.sqlite3"])
    ).status_code == 404
    with pytest.raises(ValueError):
        system_backup.get_backup_path("../evil.sqlite3")

