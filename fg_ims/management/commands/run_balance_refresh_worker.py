import time

from django.core.management.base import BaseCommand
from django.db import close_old_connections

from fg_ims.balance_refresh import (
    mark_balance_refresh_failed,
    process_next_balance_refresh_batch,
)
from fg_ims.models import BalanceRefreshJob


class Command(BaseCommand):
    help = "Continuously process queued FG IMS CRM balance refresh jobs."

    def add_arguments(self, parser):
        parser.add_argument(
            "--once",
            action="store_true",
            help="Process at most one batch and exit (useful for deployment checks).",
        )
        parser.add_argument(
            "--poll-seconds",
            type=float,
            default=3.0,
            help="Seconds to wait when there is no queued job (default: 3).",
        )

    def handle(self, *args, **options):
        once = options["once"]
        poll_seconds = max(1.0, options["poll_seconds"])
        self.stdout.write(self.style.SUCCESS("FG IMS balance refresh worker started."))

        while True:
            close_old_connections()
            job = BalanceRefreshJob.objects.filter(
                status__in=[
                    BalanceRefreshJob.Status.PENDING,
                    BalanceRefreshJob.Status.RUNNING,
                ]
            ).order_by("created_at", "pk").first()

            if not job:
                if once:
                    self.stdout.write("No pending balance refresh job.")
                    return
                time.sleep(poll_seconds)
                continue

            try:
                updated = process_next_balance_refresh_batch(job.pk)
                if updated:
                    self.stdout.write(
                        f"Job #{updated.pk}: {updated.status} / {updated.phase} — "
                        f"{updated.processed_items:,}/{updated.total_items:,} items."
                    )
            except Exception as exc:
                self.stderr.write(self.style.ERROR(
                    f"Balance refresh job #{job.pk} failed: {exc}"
                ))
                mark_balance_refresh_failed(job.pk, exc)

            if once:
                return
