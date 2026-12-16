from django.db import migrations


class Migration(migrations.Migration):
    dependencies = [
        ("documents", "0003_single_webp_storage"),
    ]

    operations = [
        migrations.DeleteModel(name="DocumentReplacementPolicy"),
    ]
