from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [('fg_ims', '0001_initial')]

    operations = [
        migrations.AddField(
            model_name='imsdispatch',
            name='legacy_group_key',
            field=models.CharField(blank=True, max_length=64, null=True, unique=True),
        ),
        migrations.AddField(
            model_name='imsdispatchitem',
            name='legacy_key',
            field=models.CharField(blank=True, max_length=64, null=True, unique=True),
        ),
        migrations.AddField(
            model_name='imsdispatchitem',
            name='source_timestamp',
            field=models.DateTimeField(blank=True, null=True),
        ),
    ]
