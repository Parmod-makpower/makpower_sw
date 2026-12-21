from django.core.management.base import BaseCommand, CommandError

from fg_ims.balance_refresh import run_balance_refresh_inline


class Command(BaseCommand):
    help = "Rebuild CRM balances using the resumable batch refresh service."

    def handle(self, *args, **options):
        try:
            processed = run_balance_refresh_inline()
        except Exception as exc:
            raise CommandError(str(exc)) from exc
        self.stdout.write(self.style.SUCCESS(
            f"Completed. Refreshed {processed:,} CRM order items."
        ))
