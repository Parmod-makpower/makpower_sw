import uuid
import django.core.validators
import django.db.models.deletion
from django.conf import settings
from django.db import migrations, models

class Migration(migrations.Migration):
    initial = True
    dependencies = [
        ('orders', '0027_delete_dispatchorder'),
        ('products', '0024_product_visibility_and_audit'),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]
    operations = [
        migrations.CreateModel(name='IMSLocation', fields=[
            ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
            ('name', models.CharField(db_index=True, max_length=120, unique=True)),
            ('is_active', models.BooleanField(db_index=True, default=True)),
            ('created_at', models.DateTimeField(auto_now_add=True)),
            ('created_by', models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name='fg_ims_locations_created', to=settings.AUTH_USER_MODEL)),
        ], options={'db_table':'fg_ims_location','ordering':['name']}),
        migrations.CreateModel(name='IMSImportBatch', fields=[
            ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
            ('file_name', models.CharField(blank=True, default='', max_length=255)),
            ('status', models.CharField(choices=[('PENDING','Pending'),('RUNNING','Running'),('COMPLETED','Completed'),('PARTIAL','Partial'),('FAILED','Failed')], db_index=True, default='PENDING', max_length=12)),
            ('total_rows', models.PositiveIntegerField(default=0)), ('imported_rows', models.PositiveIntegerField(default=0)),
            ('skipped_rows', models.PositiveIntegerField(default=0)), ('error_rows', models.PositiveIntegerField(default=0)),
            ('errors', models.JSONField(blank=True, default=list)), ('created_at', models.DateTimeField(auto_now_add=True)),
            ('completed_at', models.DateTimeField(blank=True, null=True)),
            ('created_by', models.ForeignKey(null=True, on_delete=django.db.models.deletion.SET_NULL, to=settings.AUTH_USER_MODEL)),
        ], options={'db_table':'fg_ims_import_batch'}),
        migrations.CreateModel(name='IMSStockBalance', fields=[
            ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
            ('quantity', models.BigIntegerField(default=0)), ('updated_at', models.DateTimeField(auto_now=True)),
            ('location', models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name='stock_balances', to='fg_ims.imslocation')),
            ('product', models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name='fg_ims_balances', to='products.product')),
        ], options={'db_table':'fg_ims_stock_balance'}),
        migrations.AddConstraint(model_name='imsstockbalance', constraint=models.UniqueConstraint(fields=('product','location'), name='fgims_unique_product_loc')),
        migrations.AddIndex(model_name='imsstockbalance', index=models.Index(fields=['location','product'], name='fgims_bal_loc_prod_idx')),
        migrations.CreateModel(name='IMSStockLedger', fields=[
            ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
            ('direction', models.CharField(choices=[('IN','Stock In'),('OUT','Stock Out')], db_index=True, max_length=3)),
            ('quantity', models.PositiveBigIntegerField(validators=[django.core.validators.MinValueValidator(1)])),
            ('transaction_date', models.DateField(db_index=True)),
            ('source', models.CharField(choices=[('PURCHASE','Purchase'),('DISPATCH','Order Dispatch'),('REJECTION','Rejection'),('REWORK','Rework'),('PARTY','Party'),('PERSON','Person'),('TRANSFER','Location Transfer'),('OPENING','Opening Stock'),('ADJUSTMENT','Adjustment'),('RETURN','Return'),('OTHER','Other')], db_index=True, max_length=20)),
            ('party_name', models.CharField(blank=True, db_index=True, default='', max_length=180)),
            ('reference', models.CharField(blank=True, db_index=True, default='', max_length=120)),
            ('external_id', models.CharField(blank=True, max_length=160, null=True, unique=True)),
            ('transfer_id', models.UUIDField(blank=True, db_index=True, null=True)),
            ('remarks', models.TextField(blank=True, default='')), ('created_at', models.DateTimeField(auto_now_add=True, db_index=True)),
            ('created_by', models.ForeignKey(null=True, on_delete=django.db.models.deletion.SET_NULL, related_name='fg_ims_ledger_entries', to=settings.AUTH_USER_MODEL)),
            ('location', models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name='ledger_entries', to='fg_ims.imslocation')),
            ('product', models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name='fg_ims_ledger', to='products.product')),
            ('reversal_of', models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.PROTECT, related_name='reversals', to='fg_ims.imsstockledger')),
        ], options={'db_table':'fg_ims_stock_ledger','ordering':['-transaction_date','-id']}),
        migrations.AddIndex(model_name='imsstockledger', index=models.Index(fields=['product','location','transaction_date','id'], name='fgims_led_prod_loc_dt')),
        migrations.AddIndex(model_name='imsstockledger', index=models.Index(fields=['source','transaction_date'], name='fgims_led_src_date')),
        migrations.AddIndex(model_name='imsstockledger', index=models.Index(fields=['location','transaction_date','id'], name='fgims_led_loc_date')),
        migrations.CreateModel(name='IMSStockAudit', fields=[
            ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
            ('action', models.CharField(default='CREATED', max_length=30)), ('before_data', models.JSONField(blank=True, default=dict)),
            ('after_data', models.JSONField(blank=True, default=dict)), ('created_at', models.DateTimeField(auto_now_add=True)),
            ('actor', models.ForeignKey(null=True, on_delete=django.db.models.deletion.SET_NULL, to=settings.AUTH_USER_MODEL)),
            ('ledger', models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name='audit_events', to='fg_ims.imsstockledger')),
        ], options={'db_table':'fg_ims_stock_audit'}),
        migrations.AddIndex(model_name='imsstockaudit', index=models.Index(fields=['created_at','id'], name='fgims_audit_date_idx')),
        migrations.CreateModel(name='IMSDispatch', fields=[
            ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
            ('dispatch_no', models.UUIDField(default=uuid.uuid4, editable=False, unique=True)), ('dispatch_date', models.DateField(db_index=True)),
            ('party_name', models.CharField(blank=True, default='', max_length=180)), ('remarks', models.TextField(blank=True, default='')),
            ('created_at', models.DateTimeField(auto_now_add=True, db_index=True)),
            ('created_by', models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name='fg_ims_dispatches_created', to=settings.AUTH_USER_MODEL)),
            ('location', models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name='dispatches', to='fg_ims.imslocation')),
            ('order', models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name='fg_ims_dispatches', to='orders.crmverifiedorder')),
        ], options={'db_table':'fg_ims_dispatch'}),
        migrations.AddIndex(model_name='imsdispatch', index=models.Index(fields=['dispatch_date','id'], name='fgims_disp_date_id')),
        migrations.CreateModel(name='IMSSamplingProduct', fields=[
            ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
            ('is_active', models.BooleanField(db_index=True, default=True)), ('created_at', models.DateTimeField(auto_now_add=True)),
            ('added_by', models.ForeignKey(null=True, on_delete=django.db.models.deletion.SET_NULL, to=settings.AUTH_USER_MODEL)),
            ('product', models.OneToOneField(on_delete=django.db.models.deletion.PROTECT, related_name='fg_ims_sampling_config', to='products.product')),
        ], options={'db_table':'fg_ims_sampling_product'}),
        migrations.CreateModel(name='IMSDispatchItem', fields=[
            ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
            ('quantity', models.PositiveBigIntegerField(validators=[django.core.validators.MinValueValidator(1)])),
            ('sampling', models.BooleanField(db_index=True, default=False)),
            ('crm_order_item', models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name='fg_ims_dispatch_items', to='orders.crmverifiedorderitem')),
            ('dispatch', models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name='items', to='fg_ims.imsdispatch')),
            ('product', models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name='fg_ims_dispatch_items', to='products.product')),
            ('stock_ledger', models.OneToOneField(on_delete=django.db.models.deletion.PROTECT, related_name='dispatch_item', to='fg_ims.imsstockledger')),
        ], options={'db_table':'fg_ims_dispatch_item'}),
        migrations.AddIndex(model_name='imsdispatchitem', index=models.Index(fields=['crm_order_item','id'], name='fgims_disp_item_order')),
    ]
