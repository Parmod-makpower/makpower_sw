from django.core.management.base import BaseCommand

from fg_ims.views import refresh_all_crm_balances


class Command(BaseCommand):
    help = "Safely rebuild CRM item balances from software-origin FG IMS dispatches."

    def handle(self, *args, **options):
        processed = refresh_all_crm_balances()
        self.stdout.write(
            self.style.SUCCESS(
                f"Completed. Refreshed {processed:,} CRM order items."
            )
        )
