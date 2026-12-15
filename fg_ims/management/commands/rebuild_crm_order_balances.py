from django.core.management.base import BaseCommand
from django.db.models import Sum
from orders.models import CRMVerifiedOrderItem
from fg_ims.models import IMSDispatchItem


class Command(BaseCommand):
    help = "Recalculate CRMVerifiedOrderItem.balance from cumulative FG IMS dispatch quantities."

    def handle(self, *args, **options):
        totals = dict(
            IMSDispatchItem.objects.values("crm_order_item_id")
            .annotate(total=Sum("quantity"))
            .values_list("crm_order_item_id", "total")
        )
        batch = []
        updated = 0
        for item in CRMVerifiedOrderItem.objects.only("id", "quantity", "balance").iterator(chunk_size=2000):
            balance = max(int(item.quantity) - int(totals.get(item.pk, 0) or 0), 0)
            if item.balance != balance:
                item.balance = balance
                batch.append(item)
            if len(batch) >= 1000:
                CRMVerifiedOrderItem.objects.bulk_update(batch, ["balance"], batch_size=1000)
                updated += len(batch)
                batch.clear()
        if batch:
            CRMVerifiedOrderItem.objects.bulk_update(batch, ["balance"], batch_size=1000)
            updated += len(batch)
        self.stdout.write(self.style.SUCCESS(f"Updated balances for {updated} CRM order items."))
