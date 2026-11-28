"""
بهینه‌سازی عکس‌های بارگذاری‌شده: تبدیل به WebP و کوچک‌کردن عکس‌های خیلی بزرگ.

- عکس جدید هنگام ذخیره (مثلاً آپلود از پنل ادمین) خودکار بهینه می‌شود (سیگنال pre_save).
- عکس‌های قدیمی را دستور `python manage.py optimize_images` یک‌بار تبدیل می‌کند.
- هر خطایی (فایل خراب، فرمت ناشناخته، ...) فقط یعنی عکس اصلی دست‌نخورده ذخیره می‌شود؛
  آپلود هیچ‌وقت به‌خاطر بهینه‌سازی شکست نمی‌خورد.
"""
import io
import logging
import os

from PIL import Image, ImageOps

logger = logging.getLogger(__name__)

MAX_SIZE = 1600  # حداکثر طول بزرگ‌ترین ضلع (پیکسل)
QUALITY = 80

# فقط عکس‌های محتوای سایت. فایل چاپ مشتری (print_file)، طرح‌ها (Design.thumbnail)
# و عکس‌های هوش مصنوعی عمداً نیستند چون کیفیت اصلی‌شان مهم است.
OPTIMIZED_FIELDS = {
    "catalog.Category": ["image"],
    "catalog.ProductImage": ["image"],
    "catalog.ProductCard": ["primary_image", "hover_image"],
    "gallery.GalleryImage": ["image"],
    "reviews.Testimonial": ["avatar"],
}


def optimize_image(fileobj, original_size=None, max_size=MAX_SIZE, quality=QUALITY):
    """
    بایت‌های WebP بهینه‌شده را برمی‌گرداند، یا None اگر باید فایل اصلی بماند
    (فرمت/اندازه نیازی به تغییر ندارد، متحرک است، خراب است یا نتیجه بزرگ‌تر می‌شود).
    """
    try:
        fileobj.seek(0)
        img = Image.open(fileobj)
        if getattr(img, "is_animated", False):
            return None
        original_format = img.format
        img = ImageOps.exif_transpose(img)
        needs_resize = max(img.size) > max_size
        if original_format == "WEBP" and not needs_resize:
            return None
        if needs_resize:
            img.thumbnail((max_size, max_size), Image.Resampling.LANCZOS)
        has_alpha = img.mode in ("RGBA", "LA") or (
            img.mode == "P" and "transparency" in img.info
        )
        img = img.convert("RGBA" if has_alpha else "RGB")
        buffer = io.BytesIO()
        img.save(buffer, format="WEBP", quality=quality, method=4)
        data = buffer.getvalue()
    except Exception as exc:  # noqa: BLE001 - هر خطایی یعنی فایل اصلی بماند
        logger.warning("Image optimization skipped: %s", exc)
        return None

    if original_size and len(data) >= original_size and not needs_resize:
        return None
    return data


def webp_name(name):
    return os.path.splitext(os.path.basename(name))[0] + ".webp"


def optimize_instance_images(instance, field_names, update_fields=None):
    """عکس‌های تازه‌آپلودشده‌ی یک نمونه‌ی مدل را قبل از ذخیره بهینه می‌کند."""
    from django.core.files.base import ContentFile

    for name in field_names:
        if update_fields is not None and name not in update_fields:
            continue
        field_file = getattr(instance, name, None)
        # فایلی که قبلاً در storage ذخیره شده دوباره پردازش نمی‌شود
        if not field_file or getattr(field_file, "_committed", True):
            continue
        data = optimize_image(field_file.file, field_file.size)
        if data is None:
            continue
        setattr(instance, name, ContentFile(data, name=webp_name(field_file.name)))


def connect_signals():
    """ثبت سیگنال pre_save برای مدل‌های OPTIMIZED_FIELDS (از catalog.ready صدا زده می‌شود)."""
    from django.apps import apps
    from django.db.models.signals import pre_save

    def make_receiver(fields):
        def receiver(sender, instance, update_fields=None, **kwargs):
            optimize_instance_images(instance, fields, update_fields)

        return receiver

    for label, fields in OPTIMIZED_FIELDS.items():
        pre_save.connect(
            make_receiver(fields),
            sender=apps.get_model(label),
            weak=False,
            dispatch_uid=f"optimize_images_{label}",
        )
