# FG IMS update notes

This folder contains the FG IMS-only backend changes. No `orders`, `accounts`, `products`, or other app files are changed.

## Deployment order

1. Back up the production database before deploying any migration.
2. Deploy the updated `fg_ims` folder.
3. In the backend shell, inspect the current migration state:
   `python manage.py showmigrations fg_ims`
4. If the existing `fg_ims.0001_initial` is applied and the existing FG IMS tables are present, run:
   `python manage.py migrate fg_ims`
5. Configure a Render **Background Worker** using the same repository, Python environment, environment variables, and working directory as the web service. Start command:
   `python manage.py process_fg_ims_imports`
   The Excel upload endpoint queues a job; the background worker processes it so a large import does not occupy a Gunicorn web worker.
6. After the historical Excel upload has completed, run once:
   `python manage.py backfill_fg_ims_dispatch_inbox --batch-size 2000`
   This creates the lightweight dispatch search queue for old approved/punched CRM orders, while accounting for the FG IMS dispatch rows already imported. It is safe to rerun.

## Historical dispatch Excel format

The importer accepts `.xlsx` / `.xlsm`, with or without a header row. Columns:

1. Date
2. Item Code (must match the CRM item's product name or product ID)
3. Quantity (negative Google Sheet OUT quantities are converted to positive dispatch quantities)
4. Order Item Reference, e.g. `AM-AP11234@am-ap199316@46372.8035777431`
5. Party (informational; canonical party is taken from the CRM order)

The order reference resolves the CRM order ID, CRM item ID, CRM prefix, and Excel timestamp. The CRM item must belong to that CRM order and product. Invalid rows are skipped and included in the job's error report.

The idempotency key is based on CRM order ID + CRM item ID + source timestamp. Re-uploading the same file does not create duplicate dispatch items. If quantity changes for the same key, only that dispatch item quantity is updated. Historical rows are stored in FG IMS tables and are **not appended back to Google Sheets**, because the uploaded workbook is exported from the existing sheet; appending them again would duplicate sheet entries.

The import is processed in batches of 3,000 rows. A maximum of 250,000 rows and 50 MB per workbook is accepted. Split larger workbooks into multiple files.

## Important

- New FG IMS dispatches continue to sync to the Main FG Google Sheet using the existing integration.
- Historical imports do not invoke the old `orders` app dispatch model.
- Keep the `orders` app and its existing dispatch model untouched for this deployment.
- Run Django checks and FG IMS tests in the same environment used by the deployed backend.
