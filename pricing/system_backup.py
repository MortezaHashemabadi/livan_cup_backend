"""
پشتیبان‌گیری کامل از دیتابیس SQLite قبل از اعمال اکسل و بازگردانی یک‌کلیکی.

از SQLite Online Backup API (`Connection.backup`) استفاده می‌کند تا بدون قطع سرویس
و بدون کپی ناقص فایل (حتی با چند ورکر Gunicorn) یک اسنپ‌شات سازگار گرفته و برگرداند.
"""
import json
import re
import sqlite3
import uuid
from datetime import datetime, timezone
from pathlib import Path

from django.conf import settings
from django.db import connection

BACKUP_NAME_RE = re.compile(r"^[A-Za-z0-9_.-]+\.sqlite3$")
DEFAULT_MAX_BACKUPS = 20


def _is_memory_db(db_name):
    text = str(db_name or "")
    return not text or text == ":memory:" or "mode=memory" in text


def get_backup_dir():
    configured = getattr(settings, "PRICE_IMPORT_BACKUP_DIR", None)
    if configured:
        return Path(configured)
    db_name = connection.settings_dict.get("NAME", "")
    if connection.vendor == "sqlite" and not _is_memory_db(db_name):
        return Path(db_name).resolve().parent / "backups"
    return Path(settings.BASE_DIR) / "backups"


def _meta_path(backup_path):
    return backup_path.with_suffix(".json")


def get_backup_path(name):
    if not name or not BACKUP_NAME_RE.fullmatch(str(name)):
        raise ValueError("نام فایل بکاپ معتبر نیست.")
    backup_dir = get_backup_dir().resolve()
    candidate = (backup_dir / name).resolve()
    if candidate.parent != backup_dir or not candidate.is_file():
        raise FileNotFoundError("فایل بکاپ پیدا نشد.")
    return candidate


def backup_exists(name):
    if not name:
        return False
    try:
        get_backup_path(name)
        return True
    except (ValueError, FileNotFoundError):
        return False


def _snapshot_sqlite_to(dest_path):
    db_name = connection.settings_dict.get("NAME", "")
    dest = sqlite3.connect(str(dest_path), timeout=30.0)
    try:
        if not _is_memory_db(db_name):
            src = sqlite3.connect(str(db_name), timeout=30.0)
            try:
                src.backup(dest)
            finally:
                src.close()
        else:
            connection.ensure_connection()
            raw_conn = connection.connection
            if raw_conn.in_transaction:
                # در تست‌های django_db یک تراکنش باز روی :memory: هست؛
                # sqlite_backup روی همان اتصال در حال تراکنش قفل می‌شود، پس iterdump می‌گیریم.
                dest.executescript("\n".join(raw_conn.iterdump()))
            else:
                raw_conn.backup(dest)
    finally:
        dest.close()


def _prune_old_backups(backup_dir, max_backups, keep_name=None):
    if max_backups is None or max_backups < 1:
        return
    files = sorted(backup_dir.glob("*.sqlite3"), key=lambda p: p.stat().st_mtime, reverse=True)
    kept = 0
    for path in files:
        if keep_name and path.name == keep_name:
            kept += 1
            continue
        if kept < max_backups:
            kept += 1
            continue
        path.unlink(missing_ok=True)
        _meta_path(path).unlink(missing_ok=True)


def create_backup(*, kind="pre_import", filename="", product_name="", username="",
                  max_backups=DEFAULT_MAX_BACKUPS, keep_name=None):
    """از کل دیتابیس بکاپ می‌گیرد و نام فایل بکاپ را برمی‌گرداند."""
    if connection.vendor != "sqlite":
        raise RuntimeError("بکاپ کامل خودکار فعلاً فقط برای دیتابیس SQLite پشتیبانی می‌شود.")

    backup_dir = get_backup_dir()
    backup_dir.mkdir(parents=True, exist_ok=True)

    now = datetime.now(timezone.utc)
    stamp = now.strftime("%Y%m%d_%H%M%S")
    safe_kind = re.sub(r"[^a-z0-9_]+", "", kind.lower()) or "backup"
    name = f"{stamp}_{safe_kind}_{uuid.uuid4().hex[:6]}.sqlite3"
    dest_path = backup_dir / name

    try:
        _snapshot_sqlite_to(dest_path)
    except Exception:
        dest_path.unlink(missing_ok=True)
        raise

    meta = {
        "name": name,
        "created_at": now.isoformat(),
        "kind": safe_kind,
        "filename": str(filename or ""),
        "product_name": str(product_name or ""),
        "username": str(username or ""),
        "size_bytes": dest_path.stat().st_size,
    }
    _meta_path(dest_path).write_text(json.dumps(meta, ensure_ascii=False), encoding="utf-8")
    _prune_old_backups(backup_dir, max_backups, keep_name=keep_name or name)
    return name


def validate_backup_file(backup_path):
    with open(backup_path, "rb") as f:
        header = f.read(16)
    if header != b"SQLite format 3\x00":
        raise ValueError("فایل بکاپ فرمت معتبر SQLite ندارد.")
    conn = sqlite3.connect(str(backup_path), timeout=10.0)
    try:
        row = conn.execute("PRAGMA quick_check").fetchone()
    finally:
        conn.close()
    if not row or row[0] != "ok":
        raise ValueError("فایل بکاپ سالم نیست و بازگردانی متوقف شد.")


def restore_backup(name, *, username=""):
    """
    کل دیتابیس را به فایل بکاپ برمی‌گرداند.
    قبل از بازگردانی یک بکاپ ایمنی (pre_restore) می‌گیرد تا چیزی از دست نرود.
    """
    if connection.vendor != "sqlite":
        raise RuntimeError("بازگردانی کامل خودکار فعلاً فقط برای دیتابیس SQLite پشتیبانی می‌شود.")

    backup_path = get_backup_path(name)
    validate_backup_file(backup_path)

    safety_name = create_backup(
        kind="pre_restore",
        filename=name,
        username=username,
        keep_name=name,
    )

    db_name = connection.settings_dict.get("NAME", "")
    src = sqlite3.connect(str(backup_path), timeout=30.0)
    try:
        if not _is_memory_db(db_name):
            connection.close()
            dest = sqlite3.connect(str(db_name), timeout=30.0)
            try:
                src.backup(dest)
            finally:
                dest.close()
        else:
            connection.ensure_connection()
            src.backup(connection.connection)
    finally:
        src.close()

    return safety_name


def _format_size(num_bytes):
    if num_bytes < 1024:
        return f"{num_bytes} B"
    if num_bytes < 1024 * 1024:
        return f"{num_bytes / 1024:.1f} KB"
    return f"{num_bytes / (1024 * 1024):.2f} MB"


def list_backups():
    backup_dir = get_backup_dir()
    if not backup_dir.is_dir():
        return []
    entries = []
    files = sorted(backup_dir.glob("*.sqlite3"), key=lambda p: p.stat().st_mtime, reverse=True)
    for path in files:
        meta = {}
        mp = _meta_path(path)
        if mp.is_file():
            try:
                meta = json.loads(mp.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                meta = {}
        stat = path.stat()
        size_bytes = stat.st_size
        created_raw = meta.get("created_at")
        if created_raw:
            try:
                created_dt = datetime.fromisoformat(created_raw)
            except ValueError:
                created_dt = datetime.fromtimestamp(stat.st_mtime, tz=timezone.utc)
        else:
            created_dt = datetime.fromtimestamp(stat.st_mtime, tz=timezone.utc)
        entries.append({
            "name": path.name,
            "created_at": created_dt,
            "kind": meta.get("kind", "pre_import"),
            "filename": meta.get("filename", ""),
            "product_name": meta.get("product_name", ""),
            "username": meta.get("username", ""),
            "size_bytes": size_bytes,
            "size_display": _format_size(size_bytes),
        })
    return entries
