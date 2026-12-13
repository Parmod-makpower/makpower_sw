from django.core.management.base import BaseCommand
from fg_ims.models import IMSStockLedger
from fg_ims.services.stock import append_ledger_rows_to_main_fg

class Command(BaseCommand):
    help = 'Retry FG IMS ledger rows that have not synced to the Main FG Google Sheet.'

    def add_arguments(self, parser):
        parser.add_argument('--limit', type=int, default=500)

    def handle(self, *args, **options):
        ids = list(IMSStockLedger.objects.filter(sheet_synced_at__isnull=True, sheet_id__gt='').order_by('id').values_list('id', flat=True)[:max(1, options['limit'])])
        if ids:
            append_ledger_rows_to_main_fg(ids)
        failed = IMSStockLedger.objects.filter(id__in=ids, sheet_synced_at__isnull=True).count()
        self.stdout.write(self.style.SUCCESS(f'Checked {len(ids)} rows; {failed} still pending/failed.'))
