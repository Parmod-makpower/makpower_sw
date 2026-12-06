from django.conf import settings
from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):
    dependencies = [
        ("products", "0023_productpricehistory_new_dlr_price_and_more"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.AddField(
            model_name="product", name="show_to_ss",
            field=models.BooleanField(default=True, db_index=True),
        ),
        migrations.AddField(
            model_name="product", name="show_to_ds",
            field=models.BooleanField(default=True, db_index=True),
        ),
        migrations.AddField(
            model_name="product", name="show_to_dlr",
            field=models.BooleanField(default=True, db_index=True),
        ),
        migrations.AlterField(
            model_name="product", name="is_active",
            field=models.BooleanField(default=True, db_index=True),
        ),
        migrations.CreateModel(
            name="ProductAuditLog",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("action", models.CharField(db_index=True, default="UPDATED", max_length=20)),
                ("changed_fields", models.JSONField(blank=True, default=list)),
                ("before_data", models.JSONField(blank=True, default=dict)),
                ("after_data", models.JSONField(blank=True, default=dict)),
                ("changed_at", models.DateTimeField(auto_now_add=True, db_index=True)),
                ("changed_by", models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL, related_name="product_audit_logs", to=settings.AUTH_USER_MODEL)),
                ("product", models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name="audit_logs", to="products.product")),
            ],
            options={"ordering": ["-changed_at", "-id"]},
        ),
        migrations.AddIndex(
            model_name="productauditlog",
            index=models.Index(fields=["product", "-changed_at"], name="prod_audit_prod_date_idx"),
        ),
    ]
