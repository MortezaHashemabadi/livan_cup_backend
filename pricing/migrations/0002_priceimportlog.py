import django.db.models.deletion
from django.conf import settings
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
        ('catalog', '0016_optionprice_variantoptionchoice_price_rule'),
        ('pricing', '0001_initial'),
    ]

    operations = [
        migrations.CreateModel(
            name='PriceImportLog',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('created_at', models.DateTimeField(auto_now_add=True)),
                ('filename', models.CharField(blank=True, max_length=255)),
                ('percent', models.DecimalField(decimal_places=2, default=0, max_digits=6)),
                ('rounding_step', models.PositiveIntegerField(default=50)),
                ('sync_stock', models.BooleanField(default=False)),
                ('updated_count', models.PositiveIntegerField(default=0)),
                ('changes', models.JSONField(default=list)),
                ('rolled_back', models.BooleanField(default=False)),
                ('product', models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name='+', to='catalog.product')),
                ('user', models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name='+', to=settings.AUTH_USER_MODEL)),
            ],
            options={
                'verbose_name': 'آپلود لیست قیمت',
                'verbose_name_plural': 'آپلودهای لیست قیمت',
                'ordering': ['-created_at'],
            },
        ),
    ]
