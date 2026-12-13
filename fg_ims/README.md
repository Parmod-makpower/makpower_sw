# FG IMS backend module

This folder is designed to replace the existing `backend/fg_ims` folder. It does
not require deleting or changing the legacy `enterprise` app.

## Decisions implemented

- Dispatch API access: `DIS` and `ADMIN` only. CRM cannot view pending dispatch
  orders or create dispatches.
- Dispatch location: selected on every dispatch request through `location_id`.
  Only active locations are accepted. DIS can select; ADMIN retains full access.
- Location creation/deactivation: ADMIN only. Active locations can be listed by
  FG IMS roles.
- Sampling report: ADMIN sees all parties; CRM sees only parties assigned to
  that CRM; all other roles receive HTTP 403.
- Dispatchable orders: `CRMVerifiedOrder.status == "APPROVED"` and `punched=True`.
- Partial dispatch is supported. Total dispatch quantity cannot exceed the
  verified order-item quantity.
- Sampling-mapped products are automatically marked as sampling on dispatch.
- Negative stock is allowed. Every stock movement updates the append-only ledger,
  cached product/location balance, and audit record in one database transaction.
- Transfers create paired OUT and IN ledger movements with the same transfer UUID.
- Legacy import reads signed Stock values (negative OUT, positive IN), preserves
  the supplied sheet ID in `reference`, and uses a separate row fingerprint for
  retry-safe imports. This allows multiple product rows to share one timestamp ID.
- Export is a real XLSX workbook and preserves the exact six-column order:
  `Date, Item Name, Stock, ID, Party, Date Value`.
- Dispatch IDs export as `CRM-PREFIX + CRMVerifiedOrder.id @ crm-prefix + CRMVerifiedOrderItem.id @ Excel-date-time-serial`.
  For example: `PG-AP11092@pg-ap197683@46368.7889333218`.
- Non-dispatch IN/OUT rows with no supplied ID export as `@<Excel date-time serial>`.
- The sampling report shows only party/product combinations where a mapped
  product has not yet been dispatched to that party.

## API routes

Include this app under `/api/fg-ims/` in the project URL configuration.

| Method | Route | Purpose |
|---|---|---|
| GET | `locations/` | List active locations |
| POST | `locations/` | Create location (ADMIN) |
| GET | `stock/balances/` | Cached stock by product/location |
| GET, POST | `stock/ledger/` | Read ledger / manual stock movement |
| POST | `stock/transfer/` | Paired location transfer |
| POST | `stock/import/` | CSV/XLSX legacy import (ADMIN) |
| GET | `stock/import-template/` | Download six-column XLSX import template (ADMIN) |
| GET | `stock/export-sheet/` | Legacy-format XLSX export (ADMIN) |
| GET | `orders/pending-dispatch/` | Approved, punched orders with pending quantity (DIS/ADMIN); loads the pending picker list once |
| GET | `dispatches/` | Dispatch history |
| POST | `dispatches/create/` | Create partial/full dispatch (DIS/ADMIN) |
| GET, POST | `sampling/products/` | Sampling product map (ADMIN) |
| GET | `sampling/report/` | Sampling report (ADMIN/CRM) |
| GET | `reports/overview/` | Dispatch summary |
| GET | `reports/products/` | Product dispatch analytics |
| GET | `reports/parties/` | Party dispatch analytics |

### Dispatch request

```json
{
  "crm_order_id": 123,
  "location_id": 1,
  "dispatch_date": "2026-12-12",
  "remarks": "",
  "items": [
    {
      "crm_order_item_id": 456,
      "quantity": 10
    }
  ]
}
```

`dispatch_date` and `remarks` are optional. `crm_order_id`, `location_id`, and at
least one item are required. Quantities must be positive whole numbers.

### Legacy import

Download the blank XLSX template from Manage & Import, fill it, and upload a CSV or XLSX file in multipart field `file`. The six required template columns are:
- `Date`
- `Item Name` (or `Product` / `Product Name`)
- `Stock` (or `Quantity`)
- `ID`
- `Party`
- `Date Value`


Select `default_location_id` in the frontend for imported rows. The importer also accepts an optional `Location` column if added manually. The importer allows
up to 100,000 data rows per batch. Review the returned row errors before relying
on the imported balances.

### Balance reconciliation

If cached balances ever need rebuilding from the ledger, run:

```bash
python manage.py rebuild_fg_ims_balances
```

## Install / replace steps

1. Back up the current backend folder and database.
2. Replace only `backend/fg_ims` with this folder.
3. Confirm `fg_ims` is present in `INSTALLED_APPS`.
4. Confirm `path("api/fg-ims/", include("fg_ims.urls"))` is present in the
   project URL configuration.
5. Run:
   ```bash
   python manage.py check
   python manage.py makemigrations --check --dry-run fg_ims
   python manage.py migrate
   python manage.py test fg_ims
   ```
6. Verify the API endpoints with DIS, CRM, and ADMIN test accounts before
   connecting the frontend.

No new model fields were introduced in this revision; the existing
`0001_initial` migration remains the schema migration for this module.

## Compatibility notes

- API route names and response field names from the existing FG IMS module are
  retained so the frontend can continue using the same endpoint paths.
- This module depends on the existing `accounts`, `orders`, and `products` apps.
- The legacy `enterprise` app is not imported by FG IMS and is not modified by
  this folder. Keep it until you independently remove its app registration,
  URL includes, imports, migrations/data dependencies, and any frontend/API
  references.
- PostgreSQL is the production database. Row-level locking is relied on for
  concurrent dispatch protection; SQLite is suitable for local functional tests
  but does not provide equivalent concurrency guarantees.


## Updated frontend performance endpoints

- `GET /reports/dashboard/`: one bounded response for dashboard summary, daily trend, top 20 products, top 20 parties, top 30 CRM users (ADMIN only), and latest 8 dispatches.
- `GET /reports/trend/`: daily dispatch series.
- `GET /reports/crms/`: CRM-wise ranking (ADMIN sees all; CRM is scoped to self).
- `GET /stock/health/`: paginated current zero/negative stock, period dispatch quantity, and top 5 parties per product.
- `GET /orders/pending-dispatch/`: returns all approved, punched orders with remaining quantity. The frontend loads this list once and filters by CRM verified ID locally (for example `AM-AP18` or `18`); typing does not call the API.
- `GET /sampling/report/?page=1&page_size=50&search=...&product_search=...`: server-paginated list of only not-yet-dispatched sample opportunities. CRM sees assigned parties; ADMIN sees all parties.

List endpoints for balances, ledger, dispatch register, and sampling product mapping use bounded pagination (50 default, 200 maximum). Dashboard recent dispatches are bounded to 8 records. Sampling pagination returns only actionable, not-yet-dispatched party/product pairs.

## Upgrade notes

Replace only the existing `fg_ims/` app folder with this folder. No model fields or migrations are changed by this update; the existing `0001_initial` migration remains the schema baseline. Existing enterprise and documents apps are not modified. After replacement, run `python manage.py check`, `python manage.py makemigrations --check --dry-run fg_ims`, `python manage.py migrate`, and `python manage.py test fg_ims`.


## Main FG live sheet posting

New dispatch, manual IN/OUT (including purchase receipts), and location-transfer ledger rows are appended to the `Main FG` worksheet using the six-column order: Date, Item Name, Stock, ID, Party, Date Value. Dispatch IDs use CRM prefix + CRM verified order PK + CRM verified item PK + Excel date/time serial. Manual stock movements use `@<Excel date/time serial>`. The human-readable sheet ID is stored separately from the database primary key and internal idempotency token.

Google Sheets writes run after the database transaction commits. A Sheets outage does not undo the stock posting; failed rows keep `sheet_sync_error` and can be retried with `python manage.py retry_sheet_sync --limit 500`. Run this command periodically (e.g. every few minutes) as a scheduled task for automatic recovery. The existing backend `credentials.json` and `SHEET_ID_NEW` configuration must remain available, and the service account must have Editor access to the spreadsheet and the `Main FG` tab.
