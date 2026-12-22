"""Background deletion worker for FG IMS transactions."""
from django.db import transaction
from django.utils import timezone

from .models import FGTransaction, FGIMSDeleteJob

DELETE_BATCH_SIZE = 500


def process_next_fgims_delete_job(job_id):
    job = FGIMSDeleteJob.objects.get(pk=job_id)
    if job.status == FGIMSDeleteJob.Status.COMPLETED:
        return job

    FGIMSDeleteJob.objects.filter(pk=job_id).update(
        status=FGIMSDeleteJob.Status.RUNNING,
        started_at=job.started_at or timezone.now(),
        heartbeat_at=timezone.now(),
        error_message="",
    )

    try:
        while True:
            job.refresh_from_db()
            if job.delete_all:
                batch_ids = list(
                    FGTransaction.objects.filter(
                        pk__gt=job.last_pk,
                        pk__lte=job.max_pk,
                    ).order_by("pk").values_list("pk", flat=True)[:DELETE_BATCH_SIZE]
                )
            else:
                start = int(job.processed_rows or 0)
                batch_ids = (job.transaction_ids or [])[start:start + DELETE_BATCH_SIZE]

            if not batch_ids:
                break

            with transaction.atomic():
                objects = list(
                    FGTransaction.objects.filter(pk__in=batch_ids).only(
                        "id", "kind", "crm_order_item_id"
                    )
                )
                touched_item_ids = {
                    obj.crm_order_item_id for obj in objects
                    if obj.kind == FGTransaction.Kind.DISPATCH and obj.crm_order_item_id
                }
                actual_deleted = len(objects)
                if batch_ids:
                    FGTransaction.objects.filter(pk__in=batch_ids).delete()

                # Keep CRM item balances and pending inbox markers consistent with
                # the deleted dispatches before this batch is committed.
                if touched_item_ids:
                    from .views import refresh_inbox_orders_for_items
                    refresh_inbox_orders_for_items(touched_item_ids, rebuild_balances=True)

                processed = min(job.total_rows, int(job.processed_rows or 0) + len(batch_ids))
                deleted = int(job.deleted_rows or 0) + actual_deleted
                updates = {
                    "processed_rows": processed,
                    "deleted_rows": deleted,
                    "progress_percent": min(99, int(processed * 100 / job.total_rows)) if job.total_rows else 99,
                    "heartbeat_at": timezone.now(),
                }
                if job.delete_all:
                    updates["last_pk"] = max(batch_ids)
                FGIMSDeleteJob.objects.filter(pk=job_id).update(**updates)

        FGIMSDeleteJob.objects.filter(pk=job_id).update(
            status=FGIMSDeleteJob.Status.COMPLETED,
            processed_rows=job.total_rows,
            progress_percent=100,
            finished_at=timezone.now(),
            heartbeat_at=timezone.now(),
        )
    except Exception as exc:
        FGIMSDeleteJob.objects.filter(pk=job_id).update(
            status=FGIMSDeleteJob.Status.FAILED,
            error_message=str(exc)[:4000],
            finished_at=timezone.now(),
            heartbeat_at=timezone.now(),
        )

    return FGIMSDeleteJob.objects.get(pk=job_id)
