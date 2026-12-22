import time
from datetime import timedelta

from django.core.management.base import BaseCommand
from django.db import close_old_connections
from django.utils import timezone

from fg_ims.legacy_import_jobs import process_next_legacy_import_job
from fg_ims.delete_jobs import process_next_fgims_delete_job
from fg_ims.models import FGIMSDeleteJob, LegacyImportJob


class Command(BaseCommand):
    help = "Continuously process FG IMS Excel imports and transaction deletion jobs."

    def add_arguments(self, parser):
        parser.add_argument("--once", action="store_true", help="Process one queued job and exit.")
        parser.add_argument("--poll-seconds", type=float, default=3.0)

    def handle(self, *args, **options):
        once = options["once"]
        poll = max(1.0, options["poll_seconds"])
        self.stdout.write(self.style.SUCCESS("FG IMS import/delete worker started."))

        while True:
            close_old_connections()
            stale_before = timezone.now() - timedelta(minutes=10)

            # Imports are idempotent by External ID and can safely be replayed.
            LegacyImportJob.objects.filter(
                status=LegacyImportJob.Status.RUNNING,
                heartbeat_at__lt=stale_before,
            ).update(
                status=LegacyImportJob.Status.PENDING,
                progress_percent=0,
                processed_rows=0,
                stats={},
                started_at=None,
            )
            FGIMSDeleteJob.objects.filter(
                status=FGIMSDeleteJob.Status.RUNNING,
                heartbeat_at__lt=stale_before,
            ).update(status=FGIMSDeleteJob.Status.PENDING, started_at=None)

            import_job = LegacyImportJob.objects.filter(
                status=LegacyImportJob.Status.PENDING
            ).order_by("created_at", "pk").first()

            if import_job:
                result = process_next_legacy_import_job(import_job.pk)
                self.stdout.write(
                    f"Import #{result.pk}: {result.status} — "
                    f"{result.processed_rows:,}/{result.total_rows:,} rows ({result.progress_percent}%)."
                )
                if once:
                    return
                continue

            delete_job = FGIMSDeleteJob.objects.filter(
                status=FGIMSDeleteJob.Status.PENDING
            ).order_by("created_at", "pk").first()

            if delete_job:
                result = process_next_fgims_delete_job(delete_job.pk)
                self.stdout.write(
                    f"Delete #{result.pk}: {result.status} — "
                    f"{result.processed_rows:,}/{result.total_rows:,} rows "
                    f"({result.progress_percent}%), deleted {result.deleted_rows:,}."
                )
                if once:
                    return
                continue

            if once:
                self.stdout.write("No pending FG IMS import or delete jobs.")
                return
            time.sleep(poll)
