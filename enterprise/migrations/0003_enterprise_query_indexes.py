from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("enterprise", "0002_remove_dispatchrecord_ent_unique_dispatch_item_and_more"),
    ]

    operations = [
        migrations.AddIndex(
            model_name="dispatchrecord",
            index=models.Index(
                fields=["integration", "dispatch_date", "id"],
                name="ent_disp_int_date_id_idx",
            ),
        ),
        migrations.AddIndex(
            model_name="dispatchrecord",
            index=models.Index(
                fields=["dispatch_date", "id"],
                name="ent_disp_date_id_idx",
            ),
        ),
        migrations.AddIndex(
            model_name="dispatchrevision",
            index=models.Index(
                fields=["changed_at", "id"],
                name="ent_rev_changed_idx",
            ),
        ),
        migrations.AddIndex(
            model_name="imssyncrun",
            index=models.Index(
                fields=["started_at", "id"],
                name="ent_sync_started_idx",
            ),
        ),
        migrations.AddIndex(
            model_name="businessalert",
            index=models.Index(
                fields=["created_at", "id"],
                name="ent_alert_created_idx",
            ),
        ),
        migrations.AddIndex(
            model_name="imsrawrecord",
            index=models.Index(
                fields=["updated_at", "id"],
                name="ent_raw_updated_idx",
            ),
        ),
    ]
