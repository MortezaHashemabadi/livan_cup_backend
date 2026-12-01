import pytest
from django.core.exceptions import ValidationError

from .models import Category, Attribute, AttributeValue, CategoryAttribute, Product, ProductVariant, ProductImage


@pytest.mark.django_db
def test_category_slug_auto_generated():
    category = Category.objects.create(name="لیوان کاغذی")
    assert category.slug


@pytest.mark.django_db
def test_product_slug_auto_generated():
    category = Category.objects.create(name="لیوان کاغذی")
    product = Product.objects.create(category=category, name="لیوان کاغذی ۸ اونسی")
    assert product.slug


@pytest.mark.django_db
def test_single_value_attribute_raises_when_multiple_values_assigned():
    category = Category.objects.create(name="لیوان کاغذی")
    attribute = Attribute.objects.create(name="سایز", slug="size")
    CategoryAttribute.objects.create(category=category, attribute=attribute, allow_multiple_values=False)
    v1 = AttributeValue.objects.create(attribute=attribute, value="8oz")
    v2 = AttributeValue.objects.create(attribute=attribute, value="10oz")
    product = Product.objects.create(category=category, name="لیوان تست")
    variant = ProductVariant.objects.create(product=product, sku="CUP-TEST-1")

    with pytest.raises(ValidationError):
        variant.validate_attribute_combination(attribute_value_ids=[v1.id, v2.id])


@pytest.mark.django_db
def test_multiple_values_allowed_for_accessory_category():
    category = Category.objects.create(name="هولدر", is_accessory=True)
    attribute = Attribute.objects.create(name="سایز", slug="size")
    CategoryAttribute.objects.create(category=category, attribute=attribute, allow_multiple_values=True)
    v1 = AttributeValue.objects.create(attribute=attribute, value="8oz")
    v2 = AttributeValue.objects.create(attribute=attribute, value="10oz")
    product = Product.objects.create(category=category, name="هولدر چندسایز")
    variant = ProductVariant.objects.create(product=product, sku="HOLDER-TEST-1")

    variant.validate_attribute_combination(attribute_value_ids=[v1.id, v2.id])  # نباید خطا بدهد


@pytest.mark.django_db
def test_product_list_returns_only_active_products(api_client):
    category = Category.objects.create(name="لیوان کاغذی")
    Product.objects.create(category=category, name="فعال", is_active=True)
    Product.objects.create(category=category, name="غیرفعال", is_active=False)

    response = api_client.get("/api/catalog/products/")
    names = [p["name"] for p in response.data]  # ← بدون ["results"]

    assert "فعال" in names
    assert "غیرفعال" not in names

@pytest.mark.django_db
def test_product_detail_by_slug(api_client):
    category = Category.objects.create(name="لیوان کاغذی")
    product = Product.objects.create(category=category, name="لیوان کاغذی ۸ اونسی")

    response = api_client.get(f"/api/catalog/products/{product.slug}/")
    assert response.status_code == 200
    assert response.data["name"] == "لیوان کاغذی ۸ اونسی"


@pytest.mark.django_db
def test_product_list_filter_by_category(api_client):
    cat1 = Category.objects.create(name="لیوان کاغذی")
    cat2 = Category.objects.create(name="لیوان پلاستیکی شفاف")
    Product.objects.create(category=cat1, name="کاغذی نمونه")
    Product.objects.create(category=cat2, name="پلاستیکی نمونه")

    response = api_client.get(f"/api/catalog/products/?category={cat1.slug}")
    names = [p["name"] for p in response.data]  # ← بدون ["results"]

    assert names == ["کاغذی نمونه"]


@pytest.mark.django_db
def test_compatible_accessories_returns_matching_size_only(api_client):
    size_attr = Attribute.objects.create(name="سایز", slug="size")
    size_8 = AttributeValue.objects.create(attribute=size_attr, value="8oz")
    size_10 = AttributeValue.objects.create(attribute=size_attr, value="10oz")

    cup_category = Category.objects.create(name="لیوان کاغذی")
    holder_category = Category.objects.create(name="هولدر", is_accessory=True)

    cup_product = Product.objects.create(category=cup_category, name="لیوان تست")
    cup_variant = ProductVariant.objects.create(product=cup_product, sku="CUP-8OZ")
    cup_variant.attribute_values.add(size_8)

    holder_product = Product.objects.create(category=holder_category, name="هولدر تست")
    matching_holder = ProductVariant.objects.create(product=holder_product, sku="HOLDER-8OZ")
    matching_holder.attribute_values.add(size_8)
    non_matching_holder = ProductVariant.objects.create(product=holder_product, sku="HOLDER-10OZ")
    non_matching_holder.attribute_values.add(size_10)

    response = api_client.get(f"/api/catalog/variants/{cup_variant.id}/compatible_accessories/")
    skus = [v["sku"] for v in response.data]

    assert "HOLDER-8OZ" in skus
    assert "HOLDER-10OZ" not in skus


@pytest.mark.django_db
def test_only_one_primary_image_per_product():
    category = Category.objects.create(name="لیوان کاغذی")
    product = Product.objects.create(category=category, name="لیوان تست")
    img1 = ProductImage.objects.create(product=product, image="test1.jpg", is_primary=True)
    img2 = ProductImage.objects.create(product=product, image="test2.jpg", is_primary=True)

    img1.refresh_from_db()
    assert img1.is_primary is False
    assert img2.is_primary is True

@pytest.mark.django_db
def test_related_variants_appear_in_product_detail(api_client):
    category = Category.objects.create(name="لیوان کاغذی")
    product1 = Product.objects.create(category=category, name="محصول اصلی")
    product2 = Product.objects.create(category=category, name="محصول مرتبط")
    variant1 = ProductVariant.objects.create(product=product1, sku="MAIN-1")
    variant2 = ProductVariant.objects.create(product=product2, sku="RELATED-1")
    variant1.related_variants.add(variant2)

    response = api_client.get(f"/api/catalog/products/{product1.slug}/")
    variant_data = response.data["variants"][0]
    related_skus = [v["sku"] for v in variant_data["related_variants"]]
    assert related_skus == ["RELATED-1"]



# ---------- جدول مرکزی قیمت آپشن‌ها ----------

from decimal import Decimal  # noqa: E402

from django.core.management import call_command  # noqa: E402
from django.db.models import ProtectedError  # noqa: E402

from pricing.models import PriceTier  # noqa: E402
from pricing.services import get_unit_price  # noqa: E402
from .models import OptionPrice, VariantOptionGroup, VariantOptionChoice, StockStatus  # noqa: E402
from .serializers import VariantOptionChoiceSerializer  # noqa: E402


def _make_variant(product, sku, base=10000):
    variant = ProductVariant.objects.create(product=product, sku=sku, stock_status=StockStatus.IN_STOCK)
    PriceTier.objects.create(variant=variant, min_quantity=1, max_quantity=None, unit_price=base)
    return variant


@pytest.fixture
def two_variants_with_central_price(db):
    category = Category.objects.create(name="بگ پارچه‌ای")
    product = Product.objects.create(category=category, name="بگ تست")
    rule = OptionPrice.objects.create(name="چاپ نقره‌ای", price=5000)
    choices = []
    for sku in ("BAG-A", "BAG-B"):
        variant = _make_variant(product, sku)
        group = VariantOptionGroup.objects.create(variant=variant, name="رنگ چاپ", is_required=False)
        choices.append(VariantOptionChoice.objects.create(group=group, name="نقره‌ای", price_rule=rule))
    return rule, choices


@pytest.mark.django_db
def test_changing_central_price_updates_all_linked_choices(two_variants_with_central_price):
    rule, (choice_a, choice_b) = two_variants_with_central_price
    assert get_unit_price(choice_a.group.variant, 10, [choice_a.id]) == 15000
    assert get_unit_price(choice_b.group.variant, 10, [choice_b.id]) == 15000

    rule.price = 5200
    rule.save()

    assert get_unit_price(choice_a.group.variant, 10, [choice_a.id]) == 15200
    assert get_unit_price(choice_b.group.variant, 10, [choice_b.id]) == 15200


@pytest.mark.django_db
def test_choice_without_central_price_uses_its_own_modifier(db):
    category = Category.objects.create(name="لیوان کاغذی")
    product = Product.objects.create(category=category, name="لیوان")
    variant = _make_variant(product, "CUP-1", base=1000)
    group = VariantOptionGroup.objects.create(variant=variant, name="تعداد جداره", is_required=False)
    choice = VariantOptionChoice.objects.create(group=group, name="2 جداره", price_modifier=500)

    assert choice.price == 500
    assert get_unit_price(variant, 10, [choice.id]) == 1500


@pytest.mark.django_db
def test_api_exposes_effective_price_as_price_modifier(two_variants_with_central_price):
    rule, (choice_a, _) = two_variants_with_central_price
    rule.price = 5200
    rule.save()
    choice = VariantOptionChoice.objects.select_related("price_rule").get(pk=choice_a.pk)
    data = VariantOptionChoiceSerializer(choice).data
    assert Decimal(str(data["price_modifier"])) == 5200


@pytest.mark.django_db
def test_used_central_price_cannot_be_deleted(two_variants_with_central_price):
    rule, _ = two_variants_with_central_price
    with pytest.raises(ProtectedError):
        rule.delete()


@pytest.mark.django_db
def test_add_bag_options_links_central_prices_and_keeps_admin_edits(db):
    category = Category.objects.create(name="بگ پارچه‌ای")
    attribute = Attribute.objects.create(name="گرماژ")
    CategoryAttribute.objects.create(category=category, attribute=attribute, allow_multiple_values=False)
    value = AttributeValue.objects.create(attribute=attribute, value="60 گرم")
    product = Product.objects.create(category=category, name="بگ ۶۰ گرم")
    variant = _make_variant(product, "BAG-60", base=10000)
    variant.attribute_values.add(value)

    call_command("add_bag_options")

    basket = VariantOptionChoice.objects.get(group__variant=variant, name="زنبیلی")
    assert basket.price_rule.name == "دسته زنبیلی — 60 گرم"
    assert basket.price == 2500
    assert get_unit_price(variant, 10, [basket.id]) == 12500

    # قیمتی که در ادمین عوض شده، با اجرای دوباره‌ی دستور برنمی‌گردد
    OptionPrice.objects.filter(pk=basket.price_rule_id).update(price=2700)
    call_command("add_bag_options")

    basket.refresh_from_db()
    assert basket.price == 2700
    assert get_unit_price(variant, 10, [basket.id]) == 12700
    assert VariantOptionChoice.objects.filter(group__variant=variant, name="زنبیلی").count() == 1


@pytest.mark.django_db
def test_product_variant_admin_shows_attribute_values_only_and_filters_by_product(client):
    from django.urls import reverse
    from accounts.models import User

    cat = Category.objects.create(name="لیوان")
    cap = Attribute.objects.create(name="ظرفیت", slug="capacity")
    mat = Attribute.objects.create(name="جنس", slug="material")
    v_cap1 = AttributeValue.objects.create(attribute=cap, value="60cc")
    v_cap2 = AttributeValue.objects.create(attribute=cap, value="120cc")
    v_mat = AttributeValue.objects.create(attribute=mat, value="گلاسه")

    p1 = Product.objects.create(category=cat, name="لیوان اول")
    p2 = Product.objects.create(category=cat, name="لیوان دوم")
    var1 = ProductVariant.objects.create(product=p1, sku="SKU-HIDDEN-1")
    var1.attribute_values.add(v_cap1, v_mat)
    var2 = ProductVariant.objects.create(product=p2, sku="SKU-HIDDEN-2")
    var2.attribute_values.add(v_cap2)

    admin_user = User.objects.create_superuser(phone="09120000099", password="pass12345")
    client.force_login(admin_user)

    url = reverse("admin:catalog_productvariant_changelist")
    res = client.get(url)
    assert res.status_code == 200
    html = res.content.decode("utf-8")
    assert "60cc | گلاسه" in html
    assert "ظرفیت: 60cc" not in html
    assert "SKU-HIDDEN-1" not in html

    filtered = client.get(f"{url}?product__id__exact={p1.id}")
    assert filtered.status_code == 200
    f_html = filtered.content.decode("utf-8")
    assert "60cc | گلاسه" in f_html
    assert "120cc" not in f_html


@pytest.mark.django_db
def test_product_variant_description_exposed_in_product_detail_api(api_client):
    cat = Category.objects.create(name="لیوان کاغذی")
    product = Product.objects.create(category=cat, name="لیوان اختصاصی", description="توضیح کلی محصول")
    v1 = ProductVariant.objects.create(product=product, sku="V-DESC-1", description="توضیح اختصاصی وریانت اول")
    v2 = ProductVariant.objects.create(product=product, sku="V-DESC-2")

    res = api_client.get(f"/api/catalog/products/{product.slug}/")
    assert res.status_code == 200
    by_id = {v["id"]: v for v in res.data["variants"]}
    assert by_id[v1.id]["description"] == "توضیح اختصاصی وریانت اول"
    assert by_id[v2.id]["description"] == ""
