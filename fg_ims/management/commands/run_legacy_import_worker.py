import time
from datetime import timedelta
from django.utils import timezone
from django.core.management.base import BaseCommand
from django.db import close_old_connections
from fg_ims.legacy_import_jobs import process_next_legacy_import_job
from fg_ims.models import LegacyImportJob


class Command(BaseCommand):
    help = "Continuously process queued FG IMS Excel import jobs."

    def add_arguments(self, parser):
        parser.add_argument("--once", action="store_true", help="Process one queued job and exit.")
        parser.add_argument("--poll-seconds", type=float, default=3.0)

    def handle(self, *args, **options):
        once = options["once"]
        poll = max(1.0, options["poll_seconds"])
        self.stdout.write(self.style.SUCCESS("FG IMS legacy import worker started."))
        while True:
            close_old_connections()
            # Recover jobs abandoned by a killed/restarted worker. Replaying is safe
            # because the import uses External ID as its idempotent upsert key.
            stale_before = timezone.now() - timedelta(minutes=10)
            LegacyImportJob.objects.filter(
                status=LegacyImportJob.Status.RUNNING,
                heartbeat_at__lt=stale_before,
            ).update(status=LegacyImportJob.Status.PENDING, progress_percent=0,
                     processed_rows=0, stats={}, started_at=None)
            job = LegacyImportJob.objects.filter(
                status=LegacyImportJob.Status.PENDING
            ).order_by("created_at", "pk").first()
            if not job:
                if once:
                    self.stdout.write("No pending FG IMS import job.")
                    return
                time.sleep(poll)
                continue
            result = process_next_legacy_import_job(job.pk)
            self.stdout.write(
                f"Import #{result.pk}: {result.status} — "
                f"{result.processed_rows:,}/{result.total_rows:,} rows ({result.progress_percent}%)."
            )
            if once:
                return
