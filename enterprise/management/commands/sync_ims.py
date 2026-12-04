from datetime import timedelta

from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone

from enterprise.models import IMSIntegration
from enterprise.services.dispatch_sync import sync_integration, DispatchSyncError


class Command(BaseCommand):
    help = "Synchronize active Enterprise IMS integrations whose interval is due."

    def add_arguments(self, parser):
        parser.add_argument("--integration", type=int, help="Only sync this integration ID")
        parser.add_argument("--force", action="store_true", help="Ignore sync interval and sync immediately")

    def handle(self, *args, **options):
        qs = IMSIntegration.objects.filter(is_active=True).order_by("id")
        if options.get("integration"):
            qs = qs.filter(pk=options["integration"])

        now = timezone.now()
        integrations = []
        for integration in qs:
            due = (
                options["force"]
                or integration.last_synced_at is None
                or now >= integration.last_synced_at + timedelta(minutes=integration.sync_interval_minutes)
            )
            if due:
                integrations.append(integration)

        if not integrations:
            self.stdout.write(self.style.WARNING("No active integration is due for synchronization."))
            return

        failed = 0
        for integration in integrations:
            try:
                run = sync_integration(integration)
                self.stdout.write(self.style.SUCCESS(
                    f"Integration {integration.pk}: {run.status}; fetched={run.rows_fetched}, "
                    f"created={run.rows_created}, updated={run.rows_updated}, "
                    f"unchanged={run.rows_unchanged}, failed={run.rows_failed}"
                ))
            except DispatchSyncError as exc:
                failed += 1
                self.stderr.write(self.style.ERROR(f"Integration {integration.pk}: {exc}"))
        if failed:
            raise CommandError(f"{failed} integration(s) failed.")
