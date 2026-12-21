from datetime import timedelta

from django.db.models import Sum
from django.db.models.signals import post_delete, post_save
from django.dispatch import receiver
from django.utils import timezone

from orders.models import CRMVerifiedOrder, CRMVerifiedOrderItem
from .models import DispatchInboxOrder, FGTransaction

BATCH_SIZE = 800


def refresh_balances(item_ids):
    """Rebuild the existing CRM balance field in bounded batches."""
    ids = list({int(x) for x in item_ids if x})
    for offset in range(0, len(ids), BATCH_SIZE):
        batch = ids[offset:offset + BATCH_SIZE]
        totals = dict(
            FGTransaction.objects.filter(
                crm_order_item_id__in=batch,
                kind=FGTransaction.Kind.DISPATCH,
                source=FGTransaction.Source.SOFTWARE,
            ).values("crm_order_item_id").annotate(value=Sum("signed_quantity"))
            .values_list("crm_order_item_id", "value")
        )
        items = list(CRMVerifiedOrderItem.objects.filter(pk__in=batch).only(
            CRMVerifiedOrderItem._meta.pk.name, "quantity"
        ))
        for item in items:
            item.balance = int(item.quantity or 0) + int(totals.get(item.pk) or 0)
        if items:
            CRMVerifiedOrderItem.objects.bulk_update(items, ["balance"], batch_size=BATCH_SIZE)


def refresh_balance(item_id):
    refresh_balances([item_id])


def refresh_inbox(order, rebuild_balances=True):
    if not order:
        return
    verified_at = order.verified_at
    cutoff = timezone.localdate() - timedelta(days=44)
    if order.status != "APPROVED" or not order.punched:
        DispatchInboxOrder.objects.filter(crm_order=order).delete()
        return

    # Balance initialization is independent of the 45-day dispatch inbox window.
    if rebuild_balances:
        item_ids = list(order.items.filter(is_rejected=False).values_list("id", flat=True))
        refresh_balances(item_ids)

    if not verified_at or verified_at.date() < cutoff:
        DispatchInboxOrder.objects.filter(crm_order=order).delete()
        return

    pending = CRMVerifiedOrderItem.objects.filter(
        crm_order=order, is_rejected=False, balance__gt=0
    ).exists()
    if pending:
        DispatchInboxOrder.objects.get_or_create(crm_order=order)
    else:
        DispatchInboxOrder.objects.filter(crm_order=order).delete()


@receiver(post_save, sender=CRMVerifiedOrder)
def sync_order_inbox(sender, instance, **kwargs):
    # When CRM punches an order, set each item balance to its original quantity
    # minus dispatch rows already imported for that item.
    refresh_inbox(instance)


@receiver(post_save, sender=CRMVerifiedOrderItem)
def refresh_saved_crm_item(sender, instance, **kwargs):
    if instance.crm_order_id:
        order = CRMVerifiedOrder.objects.filter(pk=instance.crm_order_id).first()
        if order:
            if order.status == "APPROVED" and order.punched:
                refresh_balance(instance.pk)
                refresh_inbox(order, rebuild_balances=False)
            return
    refresh_balance(instance.pk)


@receiver(post_save, sender=FGTransaction)
def refresh_transaction_item(sender, instance, **kwargs):
    if instance.crm_order_item_id:
        refresh_balance(instance.crm_order_item_id)
        if instance.crm_order_id:
            refresh_inbox(instance.crm_order, rebuild_balances=False)


@receiver(post_delete, sender=FGTransaction)
def refresh_deleted_transaction_item(sender, instance, **kwargs):
    if instance.crm_order_item_id:
        refresh_balance(instance.crm_order_item_id)
        if instance.crm_order_id:
            order = CRMVerifiedOrder.objects.filter(pk=instance.crm_order_id).first()
            if order:
                refresh_inbox(order, rebuild_balances=False)
