from django.db.models import Sum
from django.db.models.signals import post_save, post_delete
from django.dispatch import receiver
from orders.models import CRMVerifiedOrder, CRMVerifiedOrderItem
from .models import DispatchInboxOrder, DispatchInboxItem, IMSDispatchItem


def _supports_balance(item):
    return any(field.name == 'balance' for field in item._meta.fields)


def _refresh_item(item):
    sent = IMSDispatchItem.objects.filter(crm_order_item=item).aggregate(v=Sum('quantity'))['v'] or 0
    if _supports_balance(item):
        CRMVerifiedOrderItem.objects.filter(pk=item.pk).update(balance=int(item.quantity)-int(sent))
    if item.crm_order.status == 'APPROVED' and item.crm_order.punched:
        inbox, _ = DispatchInboxOrder.objects.get_or_create(crm_order=item.crm_order)
        if item.is_rejected or int(sent) >= int(item.quantity):
            DispatchInboxItem.objects.filter(crm_order_item=item).delete()
        else:
            DispatchInboxItem.objects.update_or_create(
                crm_order_item=item,
                defaults={'inbox_order': inbox, 'product': item.product},
            )


def sync_punched_order(order):
    if order.status != 'APPROVED' or not order.punched:
        DispatchInboxOrder.objects.filter(crm_order=order).delete()
        return
    inbox, _ = DispatchInboxOrder.objects.get_or_create(crm_order=order)
    for item in order.items.filter(is_rejected=False).select_related('product'):
        _refresh_item(item)
    DispatchInboxItem.objects.filter(inbox_order=inbox, crm_order_item__is_rejected=True).delete()


@receiver(post_save, sender=CRMVerifiedOrder)
def crm_order_punched(sender, instance, **kwargs):
    sync_punched_order(instance)


@receiver(post_save, sender=CRMVerifiedOrderItem)
def crm_order_item_saved(sender, instance, **kwargs):
    if instance.crm_order.status == 'APPROVED' and instance.crm_order.punched:
        _refresh_item(instance)


@receiver(post_save, sender=IMSDispatchItem)
def dispatch_item_saved(sender, instance, **kwargs):
    _refresh_item(instance.crm_order_item)


@receiver(post_delete, sender=IMSDispatchItem)
def dispatch_item_deleted(sender, instance, **kwargs):
    _refresh_item(instance.crm_order_item)
