from decimal import Decimal

from django import forms
from django.contrib import admin, messages
from django.core.exceptions import PermissionDenied
from django.shortcuts import redirect
from django.template.response import TemplateResponse
from django.urls import path, reverse

from catalog.models import Product
from . import price_import
from .models import Discount, PriceImportLog

SESSION_KEY = "price_import_plan"
MAX_UPLOAD_BYTES = 5 * 1024 * 1024


@admin.register(Discount)
class DiscountAdmin(admin.ModelAdmin):
    list_display = ['name', 'code', 'discount_type', 'value', 'is_active', 'valid_from', 'valid_to']
    filter_horizontal = ['categories', 'products']


class PriceImportForm(forms.Form):
    file = forms.FileField(label="فایل Excel لیست قیمت (.xlsx)")
    product = forms.ModelChoiceField(
        queryset=Product.objects.none(),
        label="این لیست مربوط به کدام محصول است؟",
        help_text="قیمت‌ها فقط روی واریانت‌های همین محصول اعمال می‌شود.",
    )
    percent = forms.DecimalField(
        label="درصد افزایش قیمت", initial=0, required=False,
        min_value=-50, max_value=200, max_digits=6, decimal_places=2,
        help_text="مثلاً 10 یعنی همه‌ی قیمت‌های فایل ۱۰٪ بیشتر ثبت شود. برای کاهش عدد منفی بنویس. خالی = بدون تغییر.",
    )
    rounding_step = forms.IntegerField(
        label="گرد کردن به مضرب (تومان)", initial=50, min_value=1,
        help_text="قیمت بعد از اعمال درصد به نزدیک‌ترین مضرب این عدد گرد می‌شود (۱ = بدون گرد کردن).",
    )
    min_quantity = forms.IntegerField(
        label="حداقل تیراژ برای واریانتی که هنوز قیمت ندارد", initial=1000, min_value=1,
    )
    sync_stock = forms.BooleanField(
        label="موجودی هم همگام شود", required=False,
        help_text="خانه‌ی «-» در فایل = واریانت ناموجود می‌شود؛ خانه‌ی دارای قیمت = واریانتِ ناموجود دوباره موجود می‌شود.",
    )
    create_missing = forms.BooleanField(
        label="برای خانه‌های دارای قیمت که واریانت ندارند، واریانت جدید بساز", required=False,
        help_text="فقط وقتی ساخته می‌شود که سایز، فرم، گرماژ و نوع آن در ویژگی‌ها تعریف شده باشد. گزینه‌های چاپ و دسته هم خودکار اضافه می‌شود.",
    )
    update_cards = forms.BooleanField(
        label="قیمت «از ...» کارت‌های محصول هم بروز شود", required=False, initial=True,
        help_text="ارزان‌ترین قیمت واریانت‌های موجودِ هر کارت (بر اساس شکل و نوع کارت) ثبت می‌شود.",
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["product"].queryset = Product.objects.order_by("name")
        if not self.is_bound:
            bag = Product.objects.filter(category__name__icontains="بگ").order_by("id").first()
            if bag:
                self.fields["product"].initial = bag.pk

    def clean_file(self):
        uploaded = self.cleaned_data["file"]
        if not uploaded.name.lower().endswith(".xlsx"):
            raise forms.ValidationError("فقط فایل .xlsx قبول می‌شود (اگر .xls است در Excel با Save As به .xlsx تبدیل کن).")
        if uploaded.size > MAX_UPLOAD_BYTES:
            raise forms.ValidationError("حجم فایل بیشتر از ۵ مگابایت است.")
        return uploaded

    def clean_percent(self):
        return self.cleaned_data.get("percent") or Decimal(0)


def _preview_rows(plan):
    rows = []
    for change in plan.changes:
        delta = None
        if change["old"] and change["new"] is not None:
            delta = round((change["new"] - change["old"]) / change["old"] * 100, 1)
        rows.append({**change, "delta": delta})
    return rows


@admin.register(PriceImportLog)
class PriceImportLogAdmin(admin.ModelAdmin):
    change_list_template = "admin/pricing/priceimportlog/change_list.html"
    list_display = ["created_at", "user", "product", "filename", "percent", "updated_count", "rolled_back"]
    list_filter = ["rolled_back", "product"]
    actions = ["rollback_selected"]

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False

    def has_rollback_permission(self, request):
        return self._allowed(request)

    @staticmethod
    def _allowed(request):
        return request.user.is_superuser or request.user.has_perm("pricing.change_pricetier")

    def get_urls(self):
        custom = [
            path("upload/", self.admin_site.admin_view(self.upload_view), name="pricing_priceimportlog_upload"),
            path("confirm/", self.admin_site.admin_view(self.confirm_view), name="pricing_priceimportlog_confirm"),
        ]
        return custom + super().get_urls()

    def _context(self, request, **extra):
        return {**self.admin_site.each_context(request), "opts": self.model._meta,
                "title": "آپلود لیست قیمت Excel", **extra}

    def upload_view(self, request):
        if not self._allowed(request):
            raise PermissionDenied
        if request.method != "POST":
            return TemplateResponse(request, "admin/pricing/price_import.html",
                                    self._context(request, form=PriceImportForm()))

        form = PriceImportForm(request.POST, request.FILES)
        if form.is_valid():
            uploaded = form.cleaned_data["file"]
            try:
                parsed = price_import.parse_file(uploaded)
            except Exception:  # noqa: BLE001 - فایل خراب/ناسازگار
                form.add_error("file", "فایل خوانده نشد؛ مطمئن شو یک فایل .xlsx سالم است.")
            else:
                product = form.cleaned_data["product"]
                percent = form.cleaned_data["percent"]
                step = form.cleaned_data["rounding_step"]
                sync_stock = form.cleaned_data["sync_stock"]
                create_missing = form.cleaned_data["create_missing"]
                update_cards = form.cleaned_data["update_cards"]
                variants = price_import.load_variants(product)
                plan = price_import.build_plan(
                    parsed, variants, percent=percent, step=step, sync_stock=sync_stock,
                    min_quantity=form.cleaned_data["min_quantity"], create_missing=create_missing,
                )
                if create_missing:
                    price_import.finalize_creations(plan, product)
                if update_cards:
                    plan.cards = price_import.preview_card_updates(product, plan, variants)
                request.session[SESSION_KEY] = {
                    **plan.as_session(), "product_id": product.pk, "filename": uploaded.name,
                    "percent": str(percent), "step": step, "sync_stock": sync_stock,
                    "update_cards": update_cards,
                }
                rows = _preview_rows(plan)
                return TemplateResponse(request, "admin/pricing/price_import.html", self._context(
                    request, form=form, preview=True, plan=plan, rows=rows,
                    can_apply=bool(rows or plan.creations or plan.cards) and not plan.errors,
                    product=product, percent=percent, step=step, filename=uploaded.name,
                    sync_stock=sync_stock,
                ))
        return TemplateResponse(request, "admin/pricing/price_import.html", self._context(request, form=form))

    def confirm_view(self, request):
        if not self._allowed(request):
            raise PermissionDenied
        upload_url = reverse("admin:pricing_priceimportlog_upload")
        data = request.session.get(SESSION_KEY)
        if request.method != "POST" or not data or data.get("token") != request.POST.get("token"):
            messages.error(request, "پیش‌نمایش منقضی شده است؛ فایل را دوباره آپلود کن.")
            return redirect(upload_url)

        plan = price_import.Plan.from_session(
            {k: data[k] for k in ("token", "changes", "unchanged", "missing", "skipped", "errors",
                                  "creations", "cards")}
        )
        if plan.errors:
            messages.error(request, "فایل خطا دارد و اعمال نشد؛ اول خطاها را در فایل اصلاح کن.")
            return redirect(upload_url)

        log = price_import.apply_plan(
            plan, user=request.user, product=Product.objects.filter(pk=data["product_id"]).first(),
            filename=data["filename"], percent=Decimal(data["percent"]), step=data["step"],
            sync_stock=data["sync_stock"], update_cards=data["update_cards"],
        )
        del request.session[SESSION_KEY]
        messages.success(request, f"{log.updated_count} واریانت بروزرسانی/ساخته شد. اگر اشتباه بود، همین آپلود را در لیست انتخاب و «برگرداندن» را بزن.")
        return redirect(reverse("admin:pricing_priceimportlog_change", args=[log.pk]))

    @admin.action(permissions=["rollback"], description="برگرداندن قیمت‌ها به قبل از آپلود(های) انتخاب‌شده")
    def rollback_selected(self, request, queryset):
        for log in queryset.order_by("-created_at"):  # از جدیدترین به قدیمی‌ترین
            if log.rolled_back:
                self.message_user(request, f"{log} قبلاً برگردانده شده بود.", messages.WARNING)
                continue
            restored, skipped = price_import.rollback_log(log)
            note = f" ({skipped} مورد بعد از آپلود دستی تغییر کرده بود و دست نخورد)" if skipped else ""
            self.message_user(request, f"{log}: {restored} مورد برگردانده شد{note}.", messages.SUCCESS)
