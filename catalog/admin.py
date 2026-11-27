# catalog/management/commands/add_bag_options.py

from django.core.management.base import BaseCommand
from django.db import transaction

from catalog.models import OptionPrice, ProductVariant, VariantOptionGroup, VariantOptionChoice


# مقدارهای اولیه (seed). قیمت‌ها در جدول «قیمت آپشن‌ها» نگهداری می‌شوند و
# این اعداد فقط وقتی استفاده می‌شوند که آن ردیف هنوز وجود نداشته باشد؛
# یعنی اجرای دوباره‌ی دستور قیمتی را که در پنل ادمین عوض کرده‌ای بازنویسی نمی‌کند.
HANDLE_PRICES = {
    '40': 2500,
    '60': 2500,
    '90': 3500,
}

PRINT_COLORS = [
    ('معمولی', 4500, True),
    ('نقره‌ای', 5000, False),
    ('فسفری', 5500, False),
    ('طلایی', 5800, False),
    ('سفید', 6000, False),
]

TWO_COLOR_PRICE_NAME = 'دو رنگ (رنگ بالا و پایین متفاوت)'
TWO_COLOR_PRICE = 5000


def central_price(name, price):
    return OptionPrice.objects.get_or_create(name=name, defaults={'price': price})[0]


def ensure_choice(group, name, rule, is_default, order):
    """گزینه را می‌سازد و (در صورت وجود) به قیمت مرکزی وصل می‌کند؛ بقیه‌ی فیلدها دست نمی‌خورد."""
    choice, _ = VariantOptionChoice.objects.get_or_create(
        group=group, name=name,
        defaults={'price_modifier': 0, 'price_rule': rule, 'is_default': is_default, 'order': order},
    )
    if choice.price_rule_id != (rule.id if rule else None):
        choice.price_rule = rule
        choice.save(update_fields=['price_rule'])
    return choice


class Command(BaseCommand):
    help = "اضافه کردن option groups به همه‌ی واریانت‌های بگ و وصل کردن آن‌ها به قیمت‌های مرکزی"

    @transaction.atomic
    def handle(self, *args, **kwargs):
        bag_variants = ProductVariant.objects.filter(
            product__category__name__icontains='بگ'
        ).prefetch_related('attribute_values__attribute')

        self.stdout.write(f"{bag_variants.count()} واریانت بگ پیدا شد")

        two_color_rule = central_price(TWO_COLOR_PRICE_NAME, TWO_COLOR_PRICE)
        print_rules = {
            name: central_price(f"چاپ {name}", price) for name, price, _ in PRINT_COLORS
        }

        for variant in bag_variants:
            # پیدا کردن گرماژ از attribute_values
            weight = None
            for av in variant.attribute_values.all():
                if av.attribute.name == 'گرماژ':
                    weight = av.value.replace('گرم', '').strip()
                    break

            if weight not in HANDLE_PRICES:
                self.stdout.write(self.style.WARNING(
                    f"  ! {variant.sku}: گرماژ «{weight}» شناخته نشد؛ رد شد"
                ))
                continue

            self.stdout.write(f"  → {variant.sku} (گرماژ: {weight})")

            # ── گروه ۱: نوع دستگیره ──
            handle_group, _ = VariantOptionGroup.objects.get_or_create(
                variant=variant, name='نوع دستگیره',
                defaults={'is_required': True, 'order': 0},
            )
            ensure_choice(handle_group, 'پانچ', None, True, 0)
            basket_rule = central_price(f"دسته زنبیلی — {weight} گرم", HANDLE_PRICES[weight])
            ensure_choice(handle_group, 'زنبیلی', basket_rule, False, 1)

            # ── گروه ۲: رنگ چاپ ──
            color_group, _ = VariantOptionGroup.objects.get_or_create(
                variant=variant, name='رنگ چاپ',
                defaults={'is_required': True, 'order': 2},
            )
            for i, (name, _price, is_default) in enumerate(PRINT_COLORS):
                ensure_choice(color_group, name, print_rules[name], is_default, i)

            # ── گروه ۳: تعداد رنگ ──
            count_group, _ = VariantOptionGroup.objects.get_or_create(
                variant=variant, name='تعداد رنگ',
                defaults={'is_required': True, 'order': 1},
            )
            ensure_choice(count_group, 'تک رنگ', None, True, 0)
            ensure_choice(count_group, 'دو رنگ', two_color_rule, False, 1)

        self.stdout.write(self.style.SUCCESS("✅ تموم شد"))
