from django.core.files.base import ContentFile
from django.conf import settings
from django.db import transaction
from django.db.models import F
from catalog.models import ProductVariant
from pricing.models import Discount
from pricing.services import (
    get_item_unit_price, get_item_problem, validate_discount, calculate_discount_amount,
)
from .models import Order, OrderItem
from accounts.services.sms import get_sms_provider


@transaction.atomic
def create_order_from_cart(cart, address, notes=''):
    items = list(cart.items.select_related('variant__product', 'design'))
    if not items:
        raise ValueError("سبد خرید خالی است")

    # همه‌ی آیتم‌های نامعتبر (زیر حداقل سفارش و...) یک‌جا گزارش می‌شوند
    problems = []
    for item in items:
        problem = get_item_problem(item)
        if problem:
            problems.append(f"{item.variant.product.name} ({item.variant.sku}): {problem}")
    if problems:
        raise ValueError(" | ".join(problems))

    line_data = []
    subtotal = 0
    for item in items:
        # قیمت پایه + آپشن‌های انتخاب‌شده (همان محاسبه‌ی سبد)
        unit_price = get_item_unit_price(item)
        line_subtotal = unit_price * item.quantity
        subtotal += line_subtotal
        line_data.append((item, unit_price, line_subtotal))

    # قفل ردیف تخفیف تا دو سفارش هم‌زمان از سقف استفاده رد نشوند
    discount = None
    discount_amount = 0
    if cart.discount_id:
        discount = Discount.objects.select_for_update().get(pk=cart.discount_id)
        validate_discount(discount, subtotal)  # ValueError می‌دهد اگر نامعتبر باشد
        discount_amount = calculate_discount_amount(discount, subtotal)

    order = Order.objects.create(
        user=cart.user,
        address=address,
        address_snapshot=f"{address.province}، {address.city}، {address.full_address}",
        discount=discount,
        discount_amount=discount_amount,
        subtotal=subtotal,
        total=subtotal - discount_amount,
        notes=notes,
    )

    for item, unit_price, line_subtotal in line_data:
        order_item = OrderItem.objects.create(
            order=order,
            variant=item.variant,
            design=item.design,
            selected_options=item.selected_options,
            fabric_color=item.fabric_color,
            print_color=item.print_color,
            top_color=item.top_color,
            bottom_color=item.bottom_color,
            quantity=item.quantity,
            unit_price=unit_price,
            subtotal=line_subtotal,
        )
        ProductVariant.objects.filter(pk=item.variant.pk).update(
            sales_count=F('sales_count') + item.quantity
        )
        if item.print_file:
            try:
                item.print_file.open('rb')
                order_item.print_file.save(
                    item.print_file.name.split('/')[-1],
                    ContentFile(item.print_file.read()),
                    save=True,
                )
            finally:
                item.print_file.close()

    if discount:
        Discount.objects.filter(pk=discount.pk).update(used_count=F('used_count') + 1)

    cart.items.all().delete()
    cart.discount = None
    cart.save(update_fields=['discount'])

    # پیامک فقط بعد از commit موفق ارسال شود
    transaction.on_commit(lambda: _notify_new_order(order))
    return order


def _notify_new_order(order):
    phone = getattr(settings, 'ORDER_NOTIFICATION_PHONE', '')
    if not phone:
        return
    try:
        message = f"سفارش جدید 1375"
        get_sms_provider().send_otp(phone, message)
    except Exception:
        pass
