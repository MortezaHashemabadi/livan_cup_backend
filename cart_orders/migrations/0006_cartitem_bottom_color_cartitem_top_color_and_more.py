from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('cart_orders', '0005_cartitem_print_color_orderitem_print_color'),
    ]

    operations = [
        migrations.AddField(
            model_name='cartitem',
            name='top_color',
            field=models.CharField(blank=True, max_length=100),
        ),
        migrations.AddField(
            model_name='cartitem',
            name='bottom_color',
            field=models.CharField(blank=True, max_length=100),
        ),
        migrations.AddField(
            model_name='orderitem',
            name='top_color',
            field=models.CharField(blank=True, max_length=100),
        ),
        migrations.AddField(
            model_name='orderitem',
            name='bottom_color',
            field=models.CharField(blank=True, max_length=100),
        ),
    ]
