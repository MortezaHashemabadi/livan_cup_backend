import io

import pytest
from PIL import Image
from django.core.files.base import ContentFile
from django.core.files.storage import default_storage
from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management import call_command

from cup_backend.image_optimization import OPTIMIZED_FIELDS, optimize_image
from .models import Category


def make_image_bytes(size=(3000, 2000), fmt="JPEG", mode="RGB"):
    img = Image.effect_noise(size, 80).convert(mode)
    buffer = io.BytesIO()
    img.save(buffer, fmt)
    return buffer.getvalue()


def test_large_jpeg_is_resized_and_converted_to_webp():
    original = make_image_bytes()
    data = optimize_image(io.BytesIO(original), len(original))

    assert data is not None and len(data) < len(original)
    result = Image.open(io.BytesIO(data))
    assert result.format == "WEBP"
    assert max(result.size) == 1600
    assert result.size == (1600, 1067)  # نسبت ابعاد حفظ می‌شود


def test_small_webp_is_left_alone():
    original = make_image_bytes(size=(800, 600), fmt="WEBP")
    assert optimize_image(io.BytesIO(original), len(original)) is None


def test_png_transparency_is_preserved():
    img = Image.new("RGBA", (2000, 2000), (255, 0, 0, 0))
    img.paste((0, 128, 255, 255), (500, 500, 1500, 1500))
    buffer = io.BytesIO()
    img.save(buffer, "PNG")

    data = optimize_image(io.BytesIO(buffer.getvalue()), len(buffer.getvalue()))
    result = Image.open(io.BytesIO(data))
    assert result.mode == "RGBA"
    assert result.getpixel((10, 10))[3] == 0  # گوشه شفاف مانده


def test_animated_gif_is_left_alone():
    frames = [Image.new("RGB", (64, 64), c) for c in ("red", "blue")]
    buffer = io.BytesIO()
    frames[0].save(buffer, "GIF", save_all=True, append_images=frames[1:], duration=100, loop=0)
    assert optimize_image(io.BytesIO(buffer.getvalue()), len(buffer.getvalue())) is None


def test_corrupt_file_never_raises():
    assert optimize_image(io.BytesIO(b"not an image"), 12) is None


def test_customer_print_files_and_designs_are_not_optimized():
    labels = " ".join(OPTIMIZED_FIELDS)
    for excluded in ("cart_orders", "designs", "ai_images"):
        assert excluded not in labels


@pytest.mark.django_db
def test_upload_through_model_is_optimized(settings, tmp_path):
    settings.MEDIA_ROOT = tmp_path
    category = Category.objects.create(
        name="تست عکس",
        image=SimpleUploadedFile("big.jpg", make_image_bytes(), content_type="image/jpeg"),
    )
    assert category.image.name.endswith(".webp")
    with default_storage.open(category.image.name, "rb") as stored:
        assert max(Image.open(stored).size) == 1600


@pytest.mark.django_db
def test_command_converts_existing_images_and_keeps_old_by_default(settings, tmp_path):
    settings.MEDIA_ROOT = tmp_path
    old_name = default_storage.save("categories/old.jpg", ContentFile(make_image_bytes()))
    category = Category.objects.create(name="قدیمی")
    Category.objects.filter(pk=category.pk).update(image=old_name)

    call_command("optimize_images", "--dry-run")
    category.refresh_from_db()
    assert category.image.name == old_name  # dry-run چیزی را عوض نمی‌کند

    call_command("optimize_images")
    category.refresh_from_db()
    assert category.image.name.endswith(".webp")
    assert default_storage.exists(category.image.name)
    assert default_storage.exists(old_name)  # فایل قدیمی تا --delete-old می‌ماند


@pytest.mark.django_db
def test_command_delete_old_removes_old_file(settings, tmp_path):
    settings.MEDIA_ROOT = tmp_path
    old_name = default_storage.save("categories/old2.jpg", ContentFile(make_image_bytes()))
    category = Category.objects.create(name="قدیمی دو")
    Category.objects.filter(pk=category.pk).update(image=old_name)

    call_command("optimize_images", "--delete-old")
    category.refresh_from_db()
    assert category.image.name.endswith(".webp")
    assert not default_storage.exists(old_name)
