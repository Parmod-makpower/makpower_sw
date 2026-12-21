"""Database-backed, resumable CRM balance refresh processing."""
from datetime import timedelta

from django.db import IntegrityError, transaction
from django.db.models import Max, Sum
from django.utils import timezone

from orders.models import CRMVerifiedOrder, CRMVerifiedOrderItem
from .models import BalanceRefreshJob, DispatchInboxOrder, FGTransaction

BATCH_SIZE = 800


def start_balance_refresh_job(user=None):
    """Create one active job, or return the already-active job."""
    existing = BalanceRefreshJob.objects.filter(active_slot=1).first()
    if existing:
        return existing, False

    max_item_pk = CRMVerifiedOrderItem.objects.aggregate(value=Max("pk"))["value"] or 0
    max_order_pk = CRMVerifiedOrder.objects.aggregate(value=Max("pk"))["value"] or 0
    cutoff = timezone.localdate() - timedelta(days=44)

    try:
        with transaction.atomic():
            job = BalanceRefreshJob.objects.create(
                status=BalanceRefreshJob.Status.PENDING,
                phase=BalanceRefreshJob.Phase.BALANCES,
                active_slot=1,
                total_items=CRMVerifiedOrderItem.objects.filter(pk__lte=max_item_pk).count(),
                max_item_pk=max_item_pk,
                max_order_pk=max_order_pk,
                inbox_cutoff_date=cutoff,
                created_by=user if getattr(user, "is_authenticated", False) else None,
            )
        return job, True
    except IntegrityError:
        # The unique active_slot is the final protection against double-clicks
        # and simultaneous requests from separate web workers.
        job = BalanceRefreshJob.objects.filter(active_slot=1).first()
        if job:
            return job, False
        raise


def _recent_orders(job):
    return CRMVerifiedOrder.objects.filter(
        pk__lte=job.max_order_pk,
        status="APPROVED",
        punched=True,
        verified_at__date__gte=job.inbox_cutoff_date,
    )


def process_next_balance_refresh_batch(job_id=None):
    """Commit exactly one bounded batch and its checkpoint atomically."""
    with transaction.atomic():
        jobs = BalanceRefreshJob.objects.select_for_update().filter(
            status__in=[
                BalanceRefreshJob.Status.PENDING,
                BalanceRefreshJob.Status.RUNNING,
            ]
        )
        if job_id is not None:
            jobs = jobs.filter(pk=job_id)
        job = jobs.order_by("created_at", "pk").first()
        if not job:
            return None

        now = timezone.now()
        if job.status == BalanceRefreshJob.Status.PENDING:
            job.status = BalanceRefreshJob.Status.RUNNING
            job.started_at = now

        if job.phase == BalanceRefreshJob.Phase.BALANCES:
            items = list(
                CRMVerifiedOrderItem.objects.filter(
                    pk__gt=job.last_processed_pk,
                    pk__lte=job.max_item_pk,
                )
                .order_by("pk")
                .only(CRMVerifiedOrderItem._meta.pk.name, "quantity")[:BATCH_SIZE]
            )
            if not items:
                job.phase = BalanceRefreshJob.Phase.INBOX_CLEANUP
            else:
                item_ids = [item.pk for item in items]
                totals = dict(
                    FGTransaction.objects.filter(
                        kind=FGTransaction.Kind.DISPATCH,
                        source=FGTransaction.Source.SOFTWARE,
                        crm_order_item_id__in=item_ids,
                    )
                    .values("crm_order_item_id")
                    .annotate(total=Sum("signed_quantity"))
                    .values_list("crm_order_item_id", "total")
                )
                for item in items:
                    # Preserve the existing business rule exactly:
                    # ordered quantity + signed SOFTWARE dispatch total.
                    # Google Sheet history is deliberately not subtracted again.
                    item.balance = int(item.quantity or 0) + int(totals.get(item.pk) or 0)

                CRMVerifiedOrderItem.objects.bulk_update(
                    items, ["balance"], batch_size=BATCH_SIZE
                )
                job.last_processed_pk = items[-1].pk
                job.processed_items += len(items)

        elif job.phase == BalanceRefreshJob.Phase.INBOX_CLEANUP:
            recent_orders = _recent_orders(job)
            pending_order_ids = CRMVerifiedOrderItem.objects.filter(
                crm_order__in=recent_orders,
                is_rejected=False,
                balance__gt=0,
            ).values_list("crm_order_id", flat=True).distinct()

            # Remove inbox markers only for recent eligible orders that no
            # longer have any positive, non-rejected item balance.
            DispatchInboxOrder.objects.filter(crm_order__in=recent_orders).exclude(
                crm_order_id__in=pending_order_ids
            ).delete()

            missing_orders = recent_orders.filter(
                items__is_rejected=False,
                items__balance__gt=0,
                fg_ims_inbox__isnull=True,
            )
            job.total_inbox_orders = missing_orders.values("pk").distinct().count()
            job.phase = BalanceRefreshJob.Phase.INBOX_CREATE

        elif job.phase == BalanceRefreshJob.Phase.INBOX_CREATE:
            missing_order_ids = list(
                _recent_orders(job)
                .filter(
                    pk__gt=job.last_inbox_order_pk,
                    items__is_rejected=False,
                    items__balance__gt=0,
                    fg_ims_inbox__isnull=True,
                )
                .order_by("pk")
                .values_list("pk", flat=True)
                .distinct()[:BATCH_SIZE]
            )
            if not missing_order_ids:
                job.phase = BalanceRefreshJob.Phase.COMPLETED
                job.status = BalanceRefreshJob.Status.COMPLETED
                job.active_slot = None
                job.finished_at = now
            else:
                DispatchInboxOrder.objects.bulk_create(
                    [DispatchInboxOrder(crm_order_id=pk) for pk in missing_order_ids],
                    ignore_conflicts=True,
                    batch_size=BATCH_SIZE,
                )
                job.last_inbox_order_pk = missing_order_ids[-1]
                job.processed_inbox_orders += len(missing_order_ids)

        if job.phase == BalanceRefreshJob.Phase.COMPLETED:
            job.status = BalanceRefreshJob.Status.COMPLETED
            job.active_slot = None
            job.finished_at = job.finished_at or now

        job.heartbeat_at = now
        job.save()
        return job


def mark_balance_refresh_failed(job_id, error):
    """Record an error without losing the last committed batch checkpoint."""
    with transaction.atomic():
        job = BalanceRefreshJob.objects.select_for_update().filter(pk=job_id).first()
        if not job or job.status == BalanceRefreshJob.Status.COMPLETED:
            return
        job.status = BalanceRefreshJob.Status.FAILED
        job.active_slot = None
        job.error_message = str(error)[:4000]
        job.finished_at = timezone.now()
        job.heartbeat_at = timezone.now()
        job.save()


def retry_balance_refresh_job(job_id):
    """Resume a failed job from its last committed phase/checkpoint."""
    try:
        with transaction.atomic():
            job = BalanceRefreshJob.objects.select_for_update().get(pk=job_id)
            if job.status != BalanceRefreshJob.Status.FAILED:
                raise ValueError("Only a failed balance refresh can be retried.")
            job.status = BalanceRefreshJob.Status.PENDING
            job.active_slot = 1
            job.error_message = ""
            job.finished_at = None
            job.started_at = None
            job.heartbeat_at = timezone.now()
            job.save()
        return job
    except IntegrityError:
        raise ValueError("Another balance refresh is already active.")


def run_balance_refresh_inline():
    """CLI compatibility helper; never call this from an HTTP request."""
    job, _created = start_balance_refresh_job()
    while job.status in (
        BalanceRefreshJob.Status.PENDING,
        BalanceRefreshJob.Status.RUNNING,
    ):
        try:
            job = process_next_balance_refresh_batch(job.pk)
        except Exception as exc:
            mark_balance_refresh_failed(job.pk, exc)
            raise
        if job is None:
            break
        if job.status == BalanceRefreshJob.Status.FAILED:
            raise RuntimeError(job.error_message or "Balance refresh failed.")
    job.refresh_from_db()
    if job.status != BalanceRefreshJob.Status.COMPLETED:
        raise RuntimeError(job.error_message or "Balance refresh did not complete.")
    return job.processed_items
