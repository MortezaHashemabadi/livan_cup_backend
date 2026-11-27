from django.core.files.base import ContentFile
from django.shortcuts import get_object_or_404
from rest_framework import viewsets, permissions, status
from rest_framework.views import APIView
from rest_framework.response import Response
from rest_framework.parsers import MultiPartParser, FormParser, JSONParser
from accounts.models import Address
from pricing.models import Discount
from .services import create_order_from_cart
from pricing.services import get_unit_price, validate_discount, calculate_discount_amount
from .models import Cart, CartItem, Order, OrderItem
from .serializers import CartSerializer, CartItemSerializer, OrderSerializer


def get_or_create_cart(user):
    cart, _ = Cart.objects.get_or_create(user=user)
    return cart


def _choice_ids(selected_options):
    return {opt.get('choice_id') for opt in (selected_options or [])}


class CartView(APIView):
    permission_classes = [permissions.IsAuthenticated]

    def get(self, request):
        cart = get_or_create_cart(request.user)
        return Response(CartSerializer(cart).data)


class CartItemViewSet(viewsets.ModelViewSet):
    serializer_class = CartItemSerializer
    permission_classes = [permissions.IsAuthenticated]

    # قبول کردن فایل (FormData) علاوه بر JSON
    parser_classes = [MultiPartParser, FormParser, JSONParser]

    def get_queryset(self):
        cart = get_or_create_cart(self.request.user)
        return cart.items.all()

    def perform_create(self, serializer):
        cart = get_or_create_cart(self.request.user)
        data = serializer.validated_data
        variant = data['variant']
        design = data.get('design')
        print_file = self.request.FILES.get('print_file')
        choice_ids = _choice_ids(data.get('selected_options'))

        # فقط آیتمی که همه‌ی مشخصاتش یکسان است ادغام می‌شود
        # (محصول، طرح، آپشن‌ها، رنگ پارچه، رنگ بالا/پایین و رنگ چاپ). اگر فایل چاپ جدید
        # فرستاده شده، آیتم جدا ساخته می‌شود تا فایل قبلی گم نشود.
        existing = None
        if not print_file:
            candidates = cart.items.filter(
                variant=variant,
                design=design,
                fabric_color=data.get('fabric_color', ''),
                print_color=data.get('print_color', ''),
                top_color=data.get('top_color', ''),
                bottom_color=data.get('bottom_color', ''),
            )
            for candidate in candidates:
                if _choice_ids(candidate.selected_options) == choice_ids:
                    existing = candidate
                    break

        if existing:
            existing.quantity += data.get('quantity', 1)
            existing.save(update_fields=['quantity'])
            serializer.instance = existing
        else:
            instance = serializer.save(cart=cart)
            if print_file:
                instance.print_file = print_file
                instance.save(update_fields=['print_file'])


class ApplyDiscountView(APIView):
    permission_classes = [permissions.IsAuthenticated]

    def post(self, request):
        code = request.data.get('code')
        cart = get_or_create_cart(request.user)
        discount = Discount.objects.filter(code=code).first()
        if not discount:
            return Response({"detail": "کد تخفیف یافت نشد"}, status=404)

        subtotal = CartSerializer().get_subtotal(cart)
        try:
            validate_discount(discount, subtotal)
        except ValueError as e:
            return Response({"detail": str(e)}, status=400)

        cart.discount = discount
        cart.save(update_fields=['discount'])
        return Response(CartSerializer(cart).data)


class RemoveDiscountView(APIView):
    permission_classes = [permissions.IsAuthenticated]

    def post(self, request):
        cart = get_or_create_cart(request.user)
        cart.discount = None
        cart.save(update_fields=['discount'])
        return Response(CartSerializer(cart).data)


class CheckoutView(APIView):
    permission_classes = [permissions.IsAuthenticated]

    def post(self, request):
        cart = get_or_create_cart(request.user)
        address = get_object_or_404(Address, id=request.data.get('address_id'), user=request.user)
        try:
            order = create_order_from_cart(cart, address, notes=request.data.get('notes', ''))
        except ValueError as e:
            return Response({"detail": str(e)}, status=400)
        return Response(OrderSerializer(order).data, status=status.HTTP_201_CREATED)


class OrderViewSet(viewsets.ReadOnlyModelViewSet):
    serializer_class = OrderSerializer
    permission_classes = [permissions.IsAuthenticated]

    def get_queryset(self):
        return Order.objects.filter(user=self.request.user).prefetch_related('items')