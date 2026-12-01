from django.core.exceptions import ValidationError
from django.db import models
from django.utils.text import slugify


class Category(models.Model):
    name = models.CharField(max_length=100)
    slug = models.SlugField(max_length=120, unique=True, blank=True)
    parent = models.ForeignKey('self', on_delete=models.CASCADE, null=True, blank=True, related_name='children')
    is_accessory = models.BooleanField(default=False)  # True برای هولدر/جعبه/درب
    is_active = models.BooleanField(default=True)
    description = models.CharField(max_length=255, blank=True)
    image = models.ImageField(upload_to='categories/', blank=True, null=True)
    price_table_axes = models.JSONField(null=True, blank=True)

    class Meta:
        verbose_name_plural = "Categories"

    def save(self, *args, **kwargs):
        if not self.slug:
            self.slug = slugify(self.name, allow_unicode=True)
        super().save(*args, **kwargs)

    def __str__(self):
        return self.name


class Attribute(models.Model):
    name = models.CharField(max_length=100)  # سایز، تعداد جداره، نوع سطح، تکسچر
    slug = models.SlugField(max_length=120, unique=True, blank=True)

    def save(self, *args, **kwargs):
        if not self.slug:
            self.slug = slugify(self.name, allow_unicode=True)
        super().save(*args, **kwargs)

    def __str__(self):
        return self.name


class AttributeValue(models.Model):
    attribute = models.ForeignKey(Attribute, on_delete=models.CASCADE, related_name='values')
    value = models.CharField(max_length=100)  # "8oz"، "2 جداره"، "گلاسه"، "کرکره‌ای"

    class Meta:
        unique_together = ('attribute', 'value')

    def __str__(self):
        return f"{self.attribute.name}: {self.value}"


class CategoryAttribute(models.Model):
    category = models.ForeignKey(Category, on_delete=models.CASCADE, related_name='category_attributes')
    attribute = models.ForeignKey(Attribute, on_delete=models.CASCADE)
    is_required = models.BooleanField(default=True)
    allow_multiple_values = models.BooleanField(default=False)  # True برای سایزِ هولدر/جعبه/درب

    class Meta:
        unique_together = ('category', 'attribute')

    def __str__(self):
        return f"{self.category.name} - {self.attribute.name}"


class Product(models.Model):
    category = models.ForeignKey(Category, on_delete=models.CASCADE, related_name='products')
    name = models.CharField(max_length=255)
    slug = models.SlugField(max_length=280, unique=True, blank=True)
    description = models.TextField(blank=True)
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)
    features = models.JSONField(default=list, blank=True)
    is_designable = models.BooleanField(default=False)

    def save(self, *args, **kwargs):
        if not self.slug:
            self.slug = slugify(self.name, allow_unicode=True)
        super().save(*args, **kwargs)

    def __str__(self):
        return self.name


class StockStatus(models.TextChoices):
    IN_STOCK = "in_stock", "موجود"
    OUT_OF_STOCK = "out_of_stock", "ناموجود"
    COMING_SOON = "coming_soon", "به‌زودی موجود می‌شود"




class ProductVariant(models.Model):
    product = models.ForeignKey(Product, on_delete=models.CASCADE, related_name='variants')
    sku = models.CharField(max_length=64, unique=True)
    attribute_values = models.ManyToManyField(AttributeValue, related_name='variants', blank=True)
    stock_status = models.CharField(max_length=20, choices=StockStatus.choices, default=StockStatus.IN_STOCK)
    available_from = models.DateField(null=True, blank=True)
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)
    related_variants = models.ManyToManyField('self', symmetrical=False, blank=True, related_name='related_to')
    is_designable = models.BooleanField(default=False)
    is_listed = models.BooleanField(default=False)
    sales_count = models.PositiveIntegerField(default=0, db_index=True)
    description = models.TextField(blank=True)

    def __str__(self):
        values = ", ".join(
            value.value for value in self.attribute_values.all()
        )
        return f"{self.product.name} ({values})"

    def validate_attribute_combination(self, attribute_value_ids=None):
        ids = attribute_value_ids if attribute_value_ids is not None else list(
            self.attribute_values.values_list('id', flat=True)
        )
        values = AttributeValue.objects.filter(id__in=ids).select_related('attribute')
        grouped = {}
        for av in values:
            grouped.setdefault(av.attribute_id, []).append(av)
        for attribute_id, vals in grouped.items():
            cat_attr = CategoryAttribute.objects.filter(
                category=self.product.category, attribute_id=attribute_id
            ).first()
            if cat_attr and not cat_attr.allow_multiple_values and len(vals) > 1:
                raise ValidationError(
                    f"برای «{self.product.category.name}»، مشخصه‌ی «{vals[0].attribute.name}» فقط یک مقدار می‌تواند داشته باشد."
                )


class ProductImage(models.Model):
    product = models.ForeignKey(Product, on_delete=models.CASCADE, related_name='images')
    image = models.ImageField(upload_to='products/%Y/%m/')
    alt_text = models.CharField(max_length=255, blank=True)
    is_primary = models.BooleanField(default=False)
    order = models.PositiveIntegerField(default=0)
    variants = models.ManyToManyField(
        ProductVariant,
        related_name='images',
        blank=True,
        help_text="اگه خالی بماند، این عکس به‌عنوان عکس پیش‌فرض/عمومی محصول استفاده می‌شود.",
    )

    class Meta:
        ordering = ['order']

    def save(self, *args, **kwargs):
        super().save(*args, **kwargs)
        if self.is_primary:
            ProductImage.objects.filter(product=self.product).exclude(pk=self.pk).update(is_primary=False)

    def __str__(self):
        return f"{self.product.name} - {self.order}"


class VariantOptionGroup(models.Model):
    """گروه آپشن: مثلاً «تعداد جداره» یا «طرح دیواره»"""
    variant = models.ForeignKey(ProductVariant, on_delete=models.CASCADE, related_name='option_groups')
    name = models.CharField(max_length=100)  # "تعداد جداره"
    is_required = models.BooleanField(default=True)
    order = models.PositiveSmallIntegerField(default=0)

    class Meta:
        ordering = ['order']
        unique_together = ('variant', 'name')

    def __str__(self):
        return f"{self.variant.sku} — {self.name}"


class OptionPrice(models.Model):
    """
    قیمت مرکزی یک آپشن، مثلاً «چاپ نقره‌ای» یا «دسته زنبیلی — 90 گرم».
    گزینه‌هایی که به این قیمت وصل‌اند (VariantOptionChoice.price_rule)
    همه با تغییر یک عدد در این‌جا آپدیت می‌شوند.
    """
    name = models.CharField(max_length=150, unique=True)
    price = models.DecimalField(max_digits=10, decimal_places=0, default=0)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['name']
        verbose_name = 'قیمت آپشن'
        verbose_name_plural = 'قیمت آپشن‌ها'

    def __str__(self):
        return f"{self.name} ({self.price})"


class VariantOptionChoice(models.Model):
    """انتخاب داخل گروه: مثلاً «2 جداره» با قیمت اضافه‌ی ۵۰۰ تومان"""
    group = models.ForeignKey(VariantOptionGroup, on_delete=models.CASCADE, related_name='choices')
    name = models.CharField(max_length=100)   # "2 جداره"
    # قیمت اختصاصی این گزینه؛ فقط وقتی استفاده می‌شود که price_rule خالی باشد
    price_modifier = models.DecimalField(max_digits=10, decimal_places=0, default=0)
    # اگر وصل باشد، قیمت از جدول مرکزی خوانده می‌شود و price_modifier نادیده است
    price_rule = models.ForeignKey(
        OptionPrice, null=True, blank=True, on_delete=models.PROTECT, related_name='choices'
    )
    is_default = models.BooleanField(default=False)
    order = models.PositiveSmallIntegerField(default=0)

    class Meta:
        ordering = ['order']
        unique_together = ('group', 'name')

    @property
    def price(self):
        """قیمت نهایی: قیمت مرکزی اگر وصل باشد، وگرنه price_modifier."""
        return self.price_rule.price if self.price_rule_id else self.price_modifier

    def __str__(self):
        sign = "+" if self.price >= 0 else ""
        return f"{self.name} ({sign}{self.price})"


class ProductCard(models.Model):
    name = models.CharField(max_length=255)
    link = models.CharField(max_length=500)
    primary_image = models.ImageField(upload_to='product_cards/%Y/%m/')
    hover_image = models.ImageField(upload_to='product_cards/%Y/%m/', null=True, blank=True)
    options = models.JSONField(default=list, blank=True)
    filter_data = models.JSONField(default=dict, blank=True)
    price_from = models.DecimalField(max_digits=12, decimal_places=0, null=True, blank=True)
    price_to = models.DecimalField(max_digits=12, decimal_places=0, null=True, blank=True)
    category = models.ForeignKey(Category, on_delete=models.SET_NULL, null=True, blank=True, related_name='product_cards')
    is_active = models.BooleanField(default=True)
    order = models.PositiveIntegerField(default=0)

    class Meta:
        ordering = ['order']

    def __str__(self):
        return self.name