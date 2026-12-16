from django.core.management.base import BaseCommand
from django.db import transaction
from django.db.models import Sum

from orders.models import CRMVerifiedOrder, CRMVerifiedOrderItem
from fg_ims.models import DispatchInboxOrder, DispatchInboxItem, IMSDispatchItem


class Command(BaseCommand):
    help = 'Backfill the FG IMS searchable dispatch queue for existing approved, punched CRM orders.'

    def add_arguments(self, parser):
        parser.add_argument('--batch-size', type=int, default=2000)

    def handle(self, *args, **options):
        batch_size = max(200, min(5000, options['batch_size']))
        order_qs = CRMVerifiedOrder.objects.filter(
            status='APPROVED', punched=True
        ).order_by('id').values_list('id', flat=True)
        total_orders = order_qs.count()
        processed = created_orders = created_items = removed_items = 0
        order_batch = []

        def process(ids):
            nonlocal processed, created_orders, created_items, removed_items
            if not ids:
                return
            with transaction.atomic():
                items = list(
                    CRMVerifiedOrderItem.objects.filter(
                        crm_order_id__in=ids, is_rejected=False
                    ).only('id', 'crm_order_id', 'product_id', 'quantity')
                )
                if not items:
                    processed += len(ids)
                    return
                item_ids = [item.pk for item in items]
                sent_map = dict(
                    IMSDispatchItem.objects.filter(crm_order_item_id__in=item_ids)
                    .values('crm_order_item_id')
                    .annotate(total=Sum('quantity'))
                    .values_list('crm_order_item_id', 'total')
                )
                existing_snapshots = set(
                    DispatchInboxItem.objects.filter(crm_order_item_id__in=item_ids)
                    .values_list('crm_order_item_id', flat=True)
                )
                pending_items = [
                    item for item in items
                    if int(sent_map.get(item.pk, 0) or 0) < int(item.quantity)
                ]
                fully_dispatched_ids = [
                    item.pk for item in items
                    if int(sent_map.get(item.pk, 0) or 0) >= int(item.quantity)
                    and item.pk in existing_snapshots
                ]
                pending_order_ids = {item.crm_order_id for item in pending_items}
                existing_order_ids = set(
                    DispatchInboxOrder.objects.filter(crm_order_id__in=pending_order_ids)
                    .values_list('crm_order_id', flat=True)
                )
                missing_orders = [
                    DispatchInboxOrder(crm_order_id=order_id)
                    for order_id in pending_order_ids if order_id not in existing_order_ids
                ]
                if missing_orders:
                    DispatchInboxOrder.objects.bulk_create(
                        missing_orders, ignore_conflicts=True, batch_size=batch_size
                    )
                created_orders += len(missing_orders)
                inbox_map = {
                    row.crm_order_id: row.id
                    for row in DispatchInboxOrder.objects.filter(crm_order_id__in=pending_order_ids)
                }
                to_create = [
                    DispatchInboxItem(
                        inbox_order_id=inbox_map[item.crm_order_id],
                        crm_order_item_id=item.pk,
                        product_id=item.product_id,
                    )
                    for item in pending_items if item.pk not in existing_snapshots
                ]
                if fully_dispatched_ids:
                    removed_items += DispatchInboxItem.objects.filter(
                        crm_order_item_id__in=fully_dispatched_ids
                    ).delete()[0]
                if to_create:
                    DispatchInboxItem.objects.bulk_create(
                        to_create, ignore_conflicts=True, batch_size=batch_size
                    )
                    created_items += len(to_create)
                processed += len(ids)

        for order_id in order_qs.iterator(chunk_size=batch_size):
            order_batch.append(order_id)
            if len(order_batch) >= batch_size:
                process(order_batch)
                order_batch.clear()
                self.stdout.write(f'Processed {processed:,}/{total_orders:,} orders')
        if order_batch:
            process(order_batch)

        self.stdout.write(self.style.SUCCESS(
            f'FG IMS inbox backfill complete · {processed:,} orders scanned · '
            f'{created_orders:,} queue orders added · {created_items:,} pending item rows added · '
            f'{removed_items:,} fully dispatched rows removed.'
        ))
