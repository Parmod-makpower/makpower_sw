from django.db import migrations, models

class Migration(migrations.Migration):
    dependencies = [('fg_ims', '0001_initial')]
    operations = [
        migrations.AddField(model_name='imsstockledger', name='sheet_id', field=models.CharField(blank=True, db_index=True, default='', max_length=220)),
        migrations.AddField(model_name='imsstockledger', name='sheet_date_value', field=models.DecimalField(blank=True, decimal_places=13, max_digits=24, null=True)),
        migrations.AddField(model_name='imsstockledger', name='sheet_synced_at', field=models.DateTimeField(blank=True, null=True)),
        migrations.AddField(model_name='imsstockledger', name='sheet_sync_error', field=models.TextField(blank=True, default='')),
    ]
