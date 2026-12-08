from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("documents", "0002_secure_upload_sessions"),
    ]

    operations = [
        migrations.AlterField(
            model_name="documentversion",
            name="original_key",
            field=models.CharField(blank=True, default="", max_length=500),
        ),
        migrations.AlterField(
            model_name="documentversion",
            name="webp_key",
            field=models.CharField(blank=True, default="", max_length=500),
        ),
        migrations.AlterField(
            model_name="documentversion",
            name="thumbnail_key",
            field=models.CharField(blank=True, default="", max_length=500),
        ),
    ]
