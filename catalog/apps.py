from django.apps import AppConfig


class CatalogConfig(AppConfig):
    name = 'catalog'

    def ready(self):
        # بهینه‌سازی خودکار عکس‌های آپلودی (catalog, gallery, reviews)
        from cup_backend.image_optimization import connect_signals

        connect_signals()
