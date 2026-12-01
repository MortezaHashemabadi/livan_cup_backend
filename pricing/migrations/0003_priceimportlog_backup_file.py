from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('pricing', '0002_priceimportlog'),
    ]

    operations = [
        migrations.AddField(
            model_name='priceimportlog',
            name='backup_file',
            field=models.CharField(blank=True, max_length=255),
        ),
    ]
