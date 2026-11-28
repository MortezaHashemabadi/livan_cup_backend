import os

from django.apps import apps
from django.core.files.base import ContentFile
from django.core.management.base import BaseCommand

from cup_backend.image_optimization import MAX_SIZE, OPTIMIZED_FIELDS, QUALITY, optimize_image


def _kb(size):
    return f"{size / 1024:.0f}KB"


def _still_referenced(name):
    """آیا فایل هنوز در یکی از فیلدهای عکس استفاده می‌شود؟ (قبل از حذف فایل قدیمی)"""
    for label, fields in OPTIMIZED_FIELDS.items():
        model = apps.get_model(label)
        for field in fields:
            if model.objects.filter(**{field: name}).exists():
                return True
    return False


class Command(BaseCommand):
    help = "تبدیل عکس‌های موجود (دسته‌ها، محصولات، کارت‌ها، گالری، نظرات) به WebP و کوچک‌کردن آن‌ها"

    def add_arguments(self, parser):
        parser.add_argument("--dry-run", action="store_true", help="فقط گزارش بده، چیزی تغییر نکند")
        parser.add_argument("--delete-old", action="store_true", help="بعد از تبدیل، فایل قدیمی را پاک کن")
        parser.add_argument("--max-size", type=int, default=MAX_SIZE, help="حداکثر طول بزرگ‌ترین ضلع (پیکسل)")
        parser.add_argument("--quality", type=int, default=QUALITY, help="کیفیت WebP (۱ تا ۱۰۰)")
        parser.add_argument("--min-kb", type=int, default=100, help="فایل‌های کوچک‌تر از این (KB) رد شوند")

    def handle(self, *args, **opts):
        dry_run = opts["dry_run"]
        converted = skipped = failed = 0
        before_total = after_total = 0

        for label, fields in OPTIMIZED_FIELDS.items():
            model = apps.get_model(label)
            for obj in model.objects.all().iterator():
                for field in fields:
                    field_file = getattr(obj, field)
                    if not field_file:
                        continue
                    name, storage = field_file.name, field_file.storage
                    try:
                        old_size = storage.size(name)
                        if old_size < opts["min_kb"] * 1024:
                            skipped += 1
                            continue
                        with storage.open(name, "rb") as handle:
                            data = optimize_image(
                                handle, old_size, opts["max_size"], opts["quality"]
                            )
                    except OSError as exc:
                        failed += 1
                        self.stdout.write(self.style.WARNING(f"  ! {label}#{obj.pk} {name}: {exc}"))
                        continue

                    if data is None:
                        skipped += 1
                        continue

                    converted += 1
                    before_total += old_size
                    after_total += len(data)
                    self.stdout.write(
                        f"  {label}#{obj.pk}.{field}: {_kb(old_size)} -> {_kb(len(data))}  ({name})"
                    )
                    if dry_run:
                        continue

                    new_name = storage.save(os.path.splitext(name)[0] + ".webp", ContentFile(data))
                    # update() تا سیگنال‌ها و فیلدهای زمان تغییر نکنند
                    model.objects.filter(pk=obj.pk).update(**{field: new_name})
                    if opts["delete_old"] and new_name != name and not _still_referenced(name):
                        storage.delete(name)

        saved = before_total - after_total
        percent = f"{saved / before_total * 100:.0f}%" if before_total else "0%"
        mode = " (dry-run: چیزی تغییر نکرد)" if dry_run else ""
        self.stdout.write(self.style.SUCCESS(
            f"تبدیل‌شده: {converted} | رد شده: {skipped} | خطا: {failed} | "
            f"{_kb(before_total)} -> {_kb(after_total)} (صرفه‌جویی {percent}){mode}"
        ))
        if converted and not dry_run and not opts["delete_old"]:
            self.stdout.write("فایل‌های قدیمی هنوز روی دیسک هستند. بعد از بررسی سایت با --delete-old پاکشان کن.")
