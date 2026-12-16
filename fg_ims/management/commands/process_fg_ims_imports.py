import time
from django.core.management.base import BaseCommand
from django.db import transaction
from django.utils import timezone

from fg_ims.legacy_import import import_legacy_dispatch_workbook
from fg_ims.models import LegacyDispatchImportJob


class Command(BaseCommand):
    help = 'Continuously process queued FG IMS legacy dispatch Excel imports.'

    def add_arguments(self, parser):
        parser.add_argument('--once', action='store_true', help='Process one queued job and exit.')
        parser.add_argument('--poll-seconds', type=float, default=5.0)
        parser.add_argument('--job-id', type=int, help='Process only this import job.')

    def handle(self, *args, **options):
        once = options['once']
        poll_seconds = max(1.0, options['poll_seconds'])
        requested_job_id = options.get('job_id')
        self.stdout.write(self.style.SUCCESS('FG IMS legacy import worker started.'))

        while True:
            job_id = None
            with transaction.atomic():
                jobs = LegacyDispatchImportJob.objects.select_for_update(skip_locked=True).filter(
                    status=LegacyDispatchImportJob.Status.QUEUED
                )
                if requested_job_id:
                    jobs = jobs.filter(pk=requested_job_id)
                job = jobs.order_by('created_at', 'id').first()
                if job:
                    job.status = LegacyDispatchImportJob.Status.PROCESSING
                    job.started_at = timezone.now()
                    job.error_message = ''
                    job.save(update_fields=['status', 'started_at', 'error_message'])
                    job_id = job.pk

            if job_id is None:
                if once:
                    return
                time.sleep(poll_seconds)
                continue

            job = LegacyDispatchImportJob.objects.get(pk=job_id)
            self.stdout.write(f'Processing FG IMS import job #{job_id}')
            try:
                import_file = job.file.storage.open(job.file.name, 'rb')
                def save_progress(stats, errors):
                    LegacyDispatchImportJob.objects.filter(pk=job_id).update(
                        rows_read=stats['rows_read'],
                        valid_rows=stats['valid_rows'],
                        created_count=stats['created'],
                        updated_count=stats['updated'],
                        unchanged_count=stats['unchanged'],
                        skipped_count=stats['skipped'],
                        error_report=errors,
                    )

                result = import_legacy_dispatch_workbook(
                    import_file, job.created_by, progress_callback=save_progress
                )
                job.refresh_from_db()
                job.rows_read = result['rows_read']
                job.valid_rows = result['valid_rows']
                job.created_count = result['created']
                job.updated_count = result['updated']
                job.unchanged_count = result['unchanged']
                job.skipped_count = result['skipped']
                job.error_report = result['errors']
                job.status = LegacyDispatchImportJob.Status.COMPLETED
                job.finished_at = timezone.now()
                job.save(update_fields=[
                    'rows_read', 'valid_rows', 'created_count', 'updated_count',
                    'unchanged_count', 'skipped_count', 'error_report', 'status', 'finished_at',
                ])
                self.stdout.write(self.style.SUCCESS(f'Completed FG IMS import job #{job_id}'))
            except Exception as exc:
                LegacyDispatchImportJob.objects.filter(pk=job_id).update(
                    status=LegacyDispatchImportJob.Status.FAILED,
                    error_message=str(exc)[:4000],
                    finished_at=timezone.now(),
                )
                self.stderr.write(self.style.ERROR(f'FG IMS import job #{job_id} failed: {exc}'))
            finally:
                try:
                    import_file.close()
                except Exception:
                    pass

            if once or requested_job_id:
                return
