import io
import pytest
from datetime import timedelta
from PIL import Image
from django.core.files.uploadedfile import SimpleUploadedFile
from django.utils import timezone

from accounts.models import User, Address
from catalog.models import (
    Category, Product, ProductVariant, StockStatus, VariantOptionGroup, VariantOptionChoice,
)
from pricing.models import PriceTier, Discount, DiscountType
from designs.models import Design
from .models import Cart, CartItem, Order


def make_test_image(name="test.png"):
    buffer = io.BytesIO()
    Image.new("RGB", (10, 10), color="blue").save(buffer, "PNG")
    buffer.seek(0)
    return SimpleUploadedFile(name, buffer.read(), content_type="image/png")


@pytest.fixture
def user1(db):
    return User.objects.create_user(phone="09121111111")


@pytest.fixture
def user2(db):
    return User.objects.create_user(phone="09122222222")


@pytest.fixture
def address1(db, user1):
    return Address.objects.create(
        user=user1, province="تهران", city="تهران", full_address="خیابان آزادی", is_default=True
    )


@pytest.fixture
def variant_with_tiers(db):
    category = Category.objects.create(name="لیوان کاغذی")
    product = Product.objects.create(category=category, name="لیوان تست")
    variant = ProductVariant.objects.create(product=product, sku="CUP-TEST-1", stock_status=StockStatus.IN_STOCK)
    PriceTier.objects.create(variant=variant, min_quantity=1, max_quantity=99, unit_price=2000)
    PriceTier.objects.create(variant=variant, min_quantity=100, max_quantity=None, unit_price=1500)
    return variant


@pytest.fixture
def out_of_stock_variant(db):
    category = Category.objects.create(name="لیوان کاغذی")
    product = Product.objects.create(category=category, name="لیوان ناموجود")
    return ProductVariant.objects.create(product=product, sku="CUP-OOS-1", stock_status=StockStatus.OUT_OF_STOCK)


@pytest.fixture
def design1(db, user1):
    return Design.objects.create(user=user1, name="طراحی من", design_data={}, thumbnail=make_test_image())


@pytest.fixture
def design2(db, user2):
    return Design.objects.create(user=user2, name="طراحی دیگری", design_data={}, thumbnail=make_test_image())


# ---------- جلوگیری از حالت‌های نامعتبر ----------

@pytest.mark.django_db
def test_cannot_add_out_of_stock_variant_to_cart(api_client, user1, out_of_stock_variant):
    api_client.force_authenticate(user=user1)
    response = api_client.post(
        "/api/cart/items/", {"variant": out_of_stock_variant.id, "quantity": 5}, format="json"
    )
    assert response.status_code == 400


@pytest.mark.django_db
def test_cannot_use_other_users_design(api_client, user1, variant_with_tiers, design2):
    api_client.force_authenticate(user=user1)
    response = api_client.post(
        "/api/cart/items/",
        {"variant": variant_with_tiers.id, "design": design2.id, "quantity": 1},
        format="json",
    )
    assert response.status_code == 400


@pytest.mark.django_db
def test_unauthenticated_cannot_access_cart(api_client):
    response = api_client.get("/api/cart/")
    assert response.status_code == 401


# ---------- منطق سبد خرید ----------

@pytest.mark.django_db
def test_adding_same_variant_increases_quantity_instead_of_new_row(api_client, user1, variant_with_tiers):
    api_client.force_authenticate(user=user1)
    api_client.post("/api/cart/items/", {"variant": variant_with_tiers.id, "quantity": 5}, format="json")
    api_client.post("/api/cart/items/", {"variant": variant_with_tiers.id, "quantity": 3}, format="json")

    cart = Cart.objects.get(user=user1)
    assert cart.items.count() == 1
    assert cart.items.first().quantity == 8


@pytest.mark.django_db
def test_cart_subtotal_uses_correct_price_tier(api_client, user1, variant_with_tiers):
    api_client.force_authenticate(user=user1)
    api_client.post("/api/cart/items/", {"variant": variant_with_tiers.id, "quantity": 150}, format="json")

    response = api_client.get("/api/cart/")
    assert response.data["subtotal"] == 150 * 1500  # تایر بالای ۱۰۰ واحد


# ---------- تخفیف ----------

@pytest.mark.django_db
def test_apply_discount_reduces_cart_total(api_client, user1, variant_with_tiers):
    Discount.objects.create(
        name="ده درصد", code="TEN10", discount_type=DiscountType.PERCENTAGE, value=10,
        valid_from=timezone.now() - timedelta(days=1), valid_to=timezone.now() + timedelta(days=1),
    )
    api_client.force_authenticate(user=user1)
    api_client.post("/api/cart/items/", {"variant": variant_with_tiers.id, "quantity": 10}, format="json")
    response = api_client.post("/api/cart/apply-discount/", {"code": "TEN10"}, format="json")

    assert response.status_code == 200
    assert response.data["discount_amount"] == 2000  # ۱۰٪ از ۲۰۰۰۰
    assert response.data["total"] == 18000


@pytest.mark.django_db
def test_apply_discount_fails_when_min_order_not_met(api_client, user1, variant_with_tiers):
    Discount.objects.create(
        name="تخفیف با حداقل سفارش", code="MIN100K", discount_type=DiscountType.FIXED, value=5000,
        min_order_amount=100000,
        valid_from=timezone.now() - timedelta(days=1), valid_to=timezone.now() + timedelta(days=1),
    )
    api_client.force_authenticate(user=user1)
    api_client.post("/api/cart/items/", {"variant": variant_with_tiers.id, "quantity": 5}, format="json")  # subtotal=10000

    response = api_client.post("/api/cart/apply-discount/", {"code": "MIN100K"}, format="json")
    assert response.status_code == 400


# ---------- Checkout ----------

@pytest.mark.django_db
def test_checkout_empty_cart_fails(api_client, user1, address1):
    api_client.force_authenticate(user=user1)
    response = api_client.post("/api/cart/checkout/", {"address_id": address1.id}, format="json")
    assert response.status_code == 400


@pytest.mark.django_db
def test_checkout_fails_when_quantity_has_no_matching_tier(api_client, user1, address1):
    category = Category.objects.create(name="لیوان کاغذی")
    product = Product.objects.create(category=category, name="لیوان محدود")
    variant = ProductVariant.objects.create(product=product, sku="CUP-LIMITED-1")
    PriceTier.objects.create(variant=variant, min_quantity=1, max_quantity=50, unit_price=2000)

    api_client.force_authenticate(user=user1)
    api_client.post("/api/cart/items/", {"variant": variant.id, "quantity": 200}, format="json")

    response = api_client.post("/api/cart/checkout/", {"address_id": address1.id}, format="json")
    assert response.status_code == 400


@pytest.mark.django_db
def test_checkout_freezes_unit_price_at_purchase_time(api_client, user1, address1, variant_with_tiers):
    api_client.force_authenticate(user=user1)
    api_client.post("/api/cart/items/", {"variant": variant_with_tiers.id, "quantity": 10}, format="json")

    response = api_client.post("/api/cart/checkout/", {"address_id": address1.id}, format="json")
    assert response.status_code == 201

    order = Order.objects.get(user=user1)
    order_item = order.items.first()
    assert order_item.unit_price == 2000
    assert order_item.subtotal == 20000

    # تغییر قیمت بعد از سفارش نباید روی سفارش قبلی اثر بگذارد
    tier = variant_with_tiers.price_tiers.get(min_quantity=1)
    tier.unit_price = 9999
    tier.save()

    order_item.refresh_from_db()
    assert order_item.unit_price == 2000


@pytest.mark.django_db
def test_checkout_copies_print_file_to_order_item(api_client, user1, address1, variant_with_tiers):
    cart = Cart.objects.create(user=user1)
    CartItem.objects.create(
        cart=cart, variant=variant_with_tiers, quantity=5, print_file=make_test_image("cart_print.png")
    )

    api_client.force_authenticate(user=user1)
    response = api_client.post("/api/cart/checkout/", {"address_id": address1.id}, format="json")
    assert response.status_code == 201

    order = Order.objects.get(user=user1)
    order_item = order.items.first()
    assert order_item.print_file
    assert "order_print_files" in order_item.print_file.name  # یعنی کپی جدا شده، نه همون مسیر سبد


@pytest.mark.django_db
def test_checkout_clears_cart_and_increments_discount_usage(api_client, user1, address1, variant_with_tiers):
    discount = Discount.objects.create(
        name="ده درصد", code="TEN10", discount_type=DiscountType.PERCENTAGE, value=10,
        valid_from=timezone.now() - timedelta(days=1), valid_to=timezone.now() + timedelta(days=1),
        used_count=0,
    )
    api_client.force_authenticate(user=user1)
    api_client.post("/api/cart/items/", {"variant": variant_with_tiers.id, "quantity": 10}, format="json")
    api_client.post("/api/cart/apply-discount/", {"code": "TEN10"}, format="json")

    response = api_client.post("/api/cart/checkout/", {"address_id": address1.id}, format="json")
    assert response.status_code == 201

    discount.refresh_from_db()
    assert discount.used_count == 1

    cart = Cart.objects.get(user=user1)
    assert cart.items.count() == 0
    assert cart.discount is None


@pytest.mark.django_db
def test_order_list_only_returns_own_orders(api_client, user1, user2, address1, variant_with_tiers):
    api_client.force_authenticate(user=user1)
    api_client.post("/api/cart/items/", {"variant": variant_with_tiers.id, "quantity": 5}, format="json")
    api_client.post("/api/cart/checkout/", {"address_id": address1.id}, format="json")

    api_client.force_authenticate(user=user2)
    response = api_client.get("/api/orders/")
    assert response.data == []

# ---------- آپشن‌های قیمت‌دار (بگ) ----------

@pytest.fixture
def bag_variant(db):
    category = Category.objects.create(name="بگ پارچه‌ای")
    product = Product.objects.create(category=category, name="بگ تست")
    variant = ProductVariant.objects.create(product=product, sku="BAG-TEST-1", stock_status=StockStatus.IN_STOCK)
    PriceTier.objects.create(variant=variant, min_quantity=1, max_quantity=None, unit_price=10000)
    handle = VariantOptionGroup.objects.create(variant=variant, name="نوع دسته", is_required=False)
    punch = VariantOptionChoice.objects.create(group=handle, name="پانچ", price_modifier=0)
    basket = VariantOptionChoice.objects.create(group=handle, name="زنبیلی", price_modifier=2500)
    color = VariantOptionGroup.objects.create(variant=variant, name="رنگ چاپ", is_required=False)
    silver = VariantOptionChoice.objects.create(group=color, name="نقره‌ای", price_modifier=5000)
    variant.choices = {"punch": punch, "basket": basket, "silver": silver}
    return variant


@pytest.mark.django_db
def test_cart_subtotal_includes_option_price_modifiers(api_client, user1, bag_variant):
    api_client.force_authenticate(user=user1)
    ch = bag_variant.choices
    api_client.post(
        "/api/cart/items/",
        {"variant": bag_variant.id, "quantity": 10, "selected_option_ids": [ch["basket"].id, ch["silver"].id]},
        format="json",
    )
    response = api_client.get("/api/cart/")
    item = response.data["items"][0]
    assert item["unit_price"] == 10000 + 2500 + 5000
    assert response.data["subtotal"] == 10 * 17500  # با قیمت آیتم یکی است


@pytest.mark.django_db
def test_checkout_includes_option_prices_and_copies_production_details(api_client, user1, address1, bag_variant):
    api_client.force_authenticate(user=user1)
    ch = bag_variant.choices
    api_client.post(
        "/api/cart/items/",
        {
            "variant": bag_variant.id, "quantity": 10,
            "selected_option_ids": [ch["basket"].id, ch["silver"].id],
            "fabric_color": "مشکی", "print_color": "نقره‌ای",
        },
        format="json",
    )
    response = api_client.post("/api/cart/checkout/", {"address_id": address1.id}, format="json")
    assert response.status_code == 201

    order = Order.objects.get(user=user1)
    order_item = order.items.first()
    assert order_item.unit_price == 17500
    assert order_item.subtotal == 175000
    assert order.subtotal == 175000
    assert order.total == 175000
    assert order_item.fabric_color == "مشکی"
    assert order_item.print_color == "نقره‌ای"
    assert {o["choice_id"] for o in order_item.selected_options} == {ch["basket"].id, ch["silver"].id}
    assert response.data["items"][0]["selected_options"]


@pytest.mark.django_db
def test_different_options_or_colors_are_not_merged(api_client, user1, bag_variant):
    api_client.force_authenticate(user=user1)
    ch = bag_variant.choices
    base = {"variant": bag_variant.id, "quantity": 5, "fabric_color": "مشکی"}
    api_client.post("/api/cart/items/", {**base, "selected_option_ids": [ch["punch"].id]}, format="json")
    api_client.post("/api/cart/items/", {**base, "selected_option_ids": [ch["basket"].id]}, format="json")
    api_client.post("/api/cart/items/", {**base, "fabric_color": "سفید", "selected_option_ids": [ch["basket"].id]}, format="json")
    # دقیقاً مثل مورد دوم: باید ادغام شود
    api_client.post("/api/cart/items/", {**base, "selected_option_ids": [ch["basket"].id]}, format="json")

    cart = Cart.objects.get(user=user1)
    assert cart.items.count() == 3
    merged = [
        i for i in cart.items.filter(fabric_color="مشکی")
        if {o["choice_id"] for o in i.selected_options} == {ch["basket"].id}
    ]
    assert len(merged) == 1
    assert merged[0].quantity == 10


@pytest.mark.django_db
def test_checkout_rolls_back_everything_on_failure(api_client, user1, address1, variant_with_tiers, monkeypatch):
    from . import services

    api_client.force_authenticate(user=user1)
    api_client.post("/api/cart/items/", {"variant": variant_with_tiers.id, "quantity": 10}, format="json")

    def boom(*args, **kwargs):
        raise RuntimeError("خطای شبیه‌سازی‌شده")

    monkeypatch.setattr(services.ProductVariant.objects, "filter", boom)
    with pytest.raises(RuntimeError):
        services.create_order_from_cart(Cart.objects.get(user=user1), address1)

    assert Order.objects.count() == 0
    assert Cart.objects.get(user=user1).items.count() == 1


# ---------- بگ دو تکه (رنگ بالا و پایین) ----------

@pytest.mark.django_db
def test_two_color_bag_requires_both_top_and_bottom(api_client, user1, bag_variant):
    api_client.force_authenticate(user=user1)
    response = api_client.post(
        "/api/cart/items/",
        {"variant": bag_variant.id, "quantity": 5, "top_color": "مشکی"},
        format="json",
    )
    assert response.status_code == 400


@pytest.mark.django_db
def test_two_color_bag_flows_to_order(api_client, user1, address1, bag_variant):
    api_client.force_authenticate(user=user1)
    response = api_client.post(
        "/api/cart/items/",
        {"variant": bag_variant.id, "quantity": 5, "top_color": "مشکی", "bottom_color": "سفید"},
        format="json",
    )
    assert response.status_code == 201
    assert response.data["top_color"] == "مشکی"

    response = api_client.post("/api/cart/checkout/", {"address_id": address1.id}, format="json")
    assert response.status_code == 201
    item = Order.objects.get(user=user1).items.first()
    assert (item.top_color, item.bottom_color) == ("مشکی", "سفید")
    assert response.data["items"][0]["bottom_color"] == "سفید"


@pytest.mark.django_db
def test_different_top_bottom_colors_are_not_merged(api_client, user1, bag_variant):
    api_client.force_authenticate(user=user1)
    base = {"variant": bag_variant.id, "quantity": 5}
    api_client.post("/api/cart/items/", {**base, "top_color": "مشکی", "bottom_color": "سفید"}, format="json")
    api_client.post("/api/cart/items/", {**base, "top_color": "سفید", "bottom_color": "مشکی"}, format="json")
    api_client.post("/api/cart/items/", {**base, "top_color": "مشکی", "bottom_color": "سفید"}, format="json")

    items = Cart.objects.get(user=user1).items.order_by("id")
    assert items.count() == 2
    assert items[0].quantity == 10


@pytest.mark.django_db
def test_patch_quantity_keeps_selected_options(api_client, user1, bag_variant):
    api_client.force_authenticate(user=user1)
    ch = bag_variant.choices
    created = api_client.post(
        "/api/cart/items/",
        {"variant": bag_variant.id, "quantity": 5, "selected_option_ids": [ch["basket"].id]},
        format="json",
    )
    item_id = created.data["id"]

    response = api_client.patch(f"/api/cart/items/{item_id}/", {"quantity": 20}, format="json")
    assert response.status_code == 200

    cart = api_client.get("/api/cart/")
    assert cart.data["items"][0]["unit_price"] == 12500  # آپشن زنبیلی نباید پاک شده باشد
    assert cart.data["subtotal"] == 20 * 12500


# ---------- حداقل سفارش ----------

def _min_order_variant(name, sku, tiers):
    category, _ = Category.objects.get_or_create(name="بگ پارچه‌ای")
    product = Product.objects.create(category=category, name=name)
    variant = ProductVariant.objects.create(product=product, sku=sku, stock_status=StockStatus.IN_STOCK)
    for min_q, max_q, price in tiers:
        PriceTier.objects.create(variant=variant, min_quantity=min_q, max_quantity=max_q, unit_price=price)
    return variant


@pytest.mark.django_db
def test_cart_flags_item_below_minimum_order(api_client, user1):
    variant = _min_order_variant("بگ حداقل هزار", "BAG-MIN-1", [(1000, None, 10000)])
    api_client.force_authenticate(user=user1)
    api_client.post("/api/cart/items/", {"variant": variant.id, "quantity": 400}, format="json")

    cart = api_client.get("/api/cart/").data
    item = cart["items"][0]
    assert item["min_quantity"] == 1000
    assert "1000" in item["error"]
    assert item["unit_price"] is None
    assert cart["can_checkout"] is False
    assert cart["issues"][0]["item_id"] == item["id"]
    assert cart["issues"][0]["product_name"] == "بگ حداقل هزار"


@pytest.mark.django_db
def test_checkout_below_minimum_returns_clear_message_for_all_items(api_client, user1, address1):
    v1 = _min_order_variant("بگ اول", "BAG-MIN-A", [(1000, None, 10000)])
    v2 = _min_order_variant("بگ دوم", "BAG-MIN-B", [(1000, None, 12000)])
    api_client.force_authenticate(user=user1)
    api_client.post("/api/cart/items/", {"variant": v1.id, "quantity": 300}, format="json")
    api_client.post("/api/cart/items/", {"variant": v2.id, "quantity": 500}, format="json")

    response = api_client.post("/api/cart/checkout/", {"address_id": address1.id}, format="json")
    assert response.status_code == 400
    detail = response.data["detail"]
    assert "بگ اول" in detail and "بگ دوم" in detail
    assert "1000" in detail
    assert Order.objects.count() == 0


@pytest.mark.django_db
def test_cart_becomes_checkout_ready_after_reaching_minimum(api_client, user1, address1):
    variant = _min_order_variant("بگ قابل خرید", "BAG-MIN-2", [(1000, None, 10000)])
    api_client.force_authenticate(user=user1)
    created = api_client.post("/api/cart/items/", {"variant": variant.id, "quantity": 400}, format="json")

    api_client.patch(f"/api/cart/items/{created.data['id']}/", {"quantity": 1000}, format="json")
    cart = api_client.get("/api/cart/").data
    assert cart["items"][0]["error"] is None
    assert cart["can_checkout"] is True
    assert cart["issues"] == []
    assert cart["subtotal"] == 1000 * 10000

    response = api_client.post("/api/cart/checkout/", {"address_id": address1.id}, format="json")
    assert response.status_code == 201


@pytest.mark.django_db
def test_quantity_in_price_tier_gap_gets_clear_message(api_client, user1):
    variant = _min_order_variant(
        "بگ با شکاف قیمت", "BAG-GAP-1", [(1000, 4999, 10000), (10000, None, 9000)]
    )
    api_client.force_authenticate(user=user1)
    api_client.post("/api/cart/items/", {"variant": variant.id, "quantity": 6000}, format="json")

    cart = api_client.get("/api/cart/").data
    assert "قیمتی ثبت نشده" in cart["items"][0]["error"]
    assert cart["can_checkout"] is False


@pytest.mark.django_db
def test_empty_cart_cannot_checkout_flag(api_client, user1):
    api_client.force_authenticate(user=user1)
    cart = api_client.get("/api/cart/").data
    assert cart["can_checkout"] is False
    assert cart["issues"] == []
