from django.core.management.base import BaseCommand
from django.db import transaction
from django.db.models import BigIntegerField, Case, F, Sum, When

from fg_ims.models import IMSStockBalance, IMSStockLedger


class Command(BaseCommand):
    help = "Rebuild cached FG IMS balances from the immutable stock ledger."

    def handle(self, *args, **options):
        rows = (
            IMSStockLedger.objects.order_by()
            .values("product_id", "location_id")
            .annotate(
                balance=Sum(
                    Case(
                        When(direction="IN", then=F("quantity")),
                        When(direction="OUT", then=-F("quantity")),
                        output_field=BigIntegerField(),
                    )
                )
            )
            .iterator(chunk_size=2000)
        )

        # Keep readers from observing a half-rebuilt projection.
        with transaction.atomic():
            IMSStockBalance.objects.all().delete()
            batch = []
            for row in rows:
                batch.append(
                    IMSStockBalance(
                        product_id=row["product_id"],
                        location_id=row["location_id"],
                        quantity=row["balance"] or 0,
                    )
                )
                if len(batch) >= 2000:
                    IMSStockBalance.objects.bulk_create(batch, batch_size=2000)
                    batch = []
            if batch:
                IMSStockBalance.objects.bulk_create(batch, batch_size=2000)

        self.stdout.write(
            self.style.SUCCESS("FG IMS stock balances rebuilt from ledger.")
        )
