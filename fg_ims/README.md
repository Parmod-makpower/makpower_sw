# FG IMS update notes

This folder contains FG IMS-only backend changes. No `orders`, `accounts`, `products`, or other app files are changed.

## Legacy dispatch import workflow

1. Open Dispatch Register / Dispatch History and download the Excel template.
2. Upload `.xlsx` or `.xlsm`. The API verifies that the uploaded file exists in the configured Django storage before creating a queued job.
3. Click **Start Import**. The API launches a detached one-shot `process_fg_ims_imports --once --job-id <id>` process. The frontend polls the job status and shows rows scanned, created, updated, skipped, and errors. You do not need to open a terminal and start the command for every upload.
4. The worker opens the file through Django's configured storage backend, not by assuming a direct filesystem path.

For a long-running production setup, a dedicated worker process can still be run with `python manage.py process_fg_ims_imports`. The web service and worker must share the same media storage. If using separate Render services, configure shared persistent/object storage (or a shared persistent disk); separate local filesystems do not share uploaded media. A persistent storage backend is also recommended so uploads survive deploys/restarts.

## Historical dispatch Excel format

Accepted columns: Date, Item Code, Quantity, Order Item Reference, Party. Negative Google Sheet OUT quantities are converted to positive dispatch quantities. The order reference resolves CRM order ID, CRM item ID, CRM prefix and source timestamp. The CRM item must belong to that order and match the product. Party text is informational; canonical party details come from the CRM order.

The import is streamed in batches of 3,000 rows, with a 250,000-row and 50 MB workbook limit. The idempotency key uses CRM order ID + CRM item ID + source timestamp. Re-uploading the same data does not create duplicate dispatch items. Historical rows are not appended back to Google Sheets.

## Dispatch search and quantity entry

Dispatch order search is debounced (320 ms), only queries after at least two characters, ignores stale responses, and caches exact searches in memory for the current page session. Quantity fields are text-based numeric inputs so browser number spinners do not change values with arrow keys; Arrow Up/Down moves focus between quantity rows, and Tab continues to work normally.

## Safety

- Historical imports write only to FG IMS dispatch tables and FG IMS dispatch inbox snapshots.
- They do not invoke the old `orders` app dispatch model.
- They are not synced back to Google Sheets.
- Keep the `orders` app and existing CRM records untouched.
- Run `python manage.py check` and FG IMS tests in the full project environment before deployment.

## Lightweight Dispatch search and timeline (Dec 2026)

- `GET orders/pending-dispatch/?mode=ids` returns only `crm_order_id` and the generated order number. It does not join or serialize party, CRM, or product data for the dropdown.
- `GET orders/pending-dispatch/?order_id=<id>` loads the selected order and its pending product rows only after the dispatcher selects an order.
- `GET orders/timeline/` lists approved, punched CRM orders that have **zero** `IMSDispatchItem` entries. An order is removed from this timeline as soon as any item is dispatched, including a partial dispatch. CRM users see only their assigned CRM orders; DIS and ADMIN can see all orders.
- Timeline date presets are `today`, `yesterday`, `last_7_days`, `last_30_days`, and `custom` (`from_date`, `to_date`).
- No migration is required for these endpoints; they use the existing dispatch inbox and dispatch item tables.
- `today` now means the actual local calendar day for CRM Orders, Dispatch Register, and Not In Stock. Legacy `latest_day` remains accepted by the backend for older clients.
