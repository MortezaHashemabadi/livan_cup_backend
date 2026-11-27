from django.db.models import DecimalField, Min, Q, Sum
from django.db.models.functions import Coalesce
from .models import DiscountType
from catalog.models import VariantOptionChoice


def get_unit_price(variant, quantity, selected_choice_ids=None):
    """
    قیمت پایه از PriceTier + جمع price_modifier آپشن‌های انتخاب‌شده
    selected_choice_ids: لیست ID های VariantOptionChoice که کاربر انتخاب کرده
    """
    tier = (
        variant.price_tiers
        .filter(min_quantity__lte=quantity)
        .filter(Q(max_quantity__gte=quantity) | Q(max_quantity__isnull=True))
        .order_by('-min_quantity')
        .first()
    )
    if not tier:
        return None

    base_price = tier.unit_price

    if selected_choice_ids:
        modifier = (
            VariantOptionChoice.objects
            .filter(id__in=selected_choice_ids, group__variant=variant)
            .aggregate(total=Sum(
                # قیمت مرکزی اگر وصل باشد، وگرنه قیمت اختصاصی خود گزینه
                Coalesce('price_rule__price', 'price_modifier', output_field=DecimalField())
            ))['total'] or 0
        )
        return base_price + modifier

    return base_price


def get_item_unit_price(item):
    """
    قیمت واحد یک آیتم سبد (CartItem) با احتساب آپشن‌های انتخاب‌شده.
    تنها نقطه‌ی محاسبه‌ی قیمت آیتم، تا سبد، جمع کل و سفارش همیشه یکسان باشند.
    """
    choice_ids = [
        opt['choice_id'] for opt in (item.selected_options or []) if opt.get('choice_id')
    ]
    return get_unit_price(item.variant, item.quantity, choice_ids)


def get_min_quantity(variant):
    """حداقل تیراژ سفارش = کوچک‌ترین min_quantity بین پله‌های قیمت (None اگر قیمتی ثبت نشده)."""
    return variant.price_tiers.aggregate(m=Min('min_quantity'))['m']


def get_item_problem(item):
    """
    اگر آیتم سبد قابل خرید نباشد پیام خطای فارسی برمی‌گرداند، وگرنه None.
    دلیل‌ها: قیمتی برای محصول ثبت نشده / زیر حداقل سفارش / تعداد در شکاف پله‌های قیمت.
    """
    min_quantity = get_min_quantity(item.variant)
    if min_quantity is None:
        return "برای این محصول قیمتی ثبت نشده است"
    if item.quantity < min_quantity:
        return f"حداقل سفارش این محصول {min_quantity} عدد است"
    if get_item_unit_price(item) is None:
        return "برای این تعداد قیمتی ثبت نشده است؛ لطفاً تعداد دیگری انتخاب کنید"
    return None


def validate_discount(discount, subtotal):
    if not discount.is_valid():
        raise ValueError("این کد تخفیف معتبر یا منقضی شده است")
    if discount.min_order_amount and subtotal < discount.min_order_amount:
        raise ValueError(f"حداقل مبلغ سفارش برای این تخفیف {discount.min_order_amount} تومان است")


def calculate_discount_amount(discount, subtotal):
    if discount.discount_type == DiscountType.PERCENTAGE:
        return min(subtotal * discount.value / 100, subtotal)
    return min(discount.value, subtotal)