# Makpower Enterprise IMS — optimized backend

This package replaces only `backend/enterprise/`. It preserves the existing Enterprise API routes and the business rule that CRM order quantity and IMS dispatch quantity are independent.

## Main changes

- Bounded API pagination: default 50 rows, user-selectable up to 200.
- Paginated dispatch, integration, sync-run, revision, alert, raw-record, daily and dimension-report endpoints.
- Lean dispatch-list serializer: revision history is loaded only from the dedicated revisions endpoint, not embedded for every dispatch row.
- SQL-level aggregation for dispatch totals and analytics; CRM item quantities are deduplicated by CRM item ID rather than by quantity value.
- Daily summary rebuild during sync now uses database grouping instead of hydrating every dispatch record as a Django model instance.
- Stable indexed ordering for high-volume list endpoints.
- Numeric order-ID searches use equality rather than a casted substring comparison.
- CRM scope is still enforced in the database query for dispatches and revisions; Owner/Admin permissions remain separate.

## Pagination response

List/report endpoints return the standard DRF page structure:

```json
{
  "count": 1234,
  "next": "…",
  "previous": null,
  "results": []
}
```

Query parameters:
- `page=1`
- `page_size=50` (maximum 200)

The updated `enterpriseDashboard` frontend uses `results` and `count` for paging.

## Reporting date windows

- Daily summaries default to the last 30 days if no date filter is supplied.
- Dimension analytics default to the last 90 days.
- Overview and compatibility dashboard default to the last 30 days.
- Explicit `days`, `from_date`, and `to_date` filters are still supported.
- CRM data scoping remains applied before aggregation.

This keeps dashboards bounded by default. Use explicit date filters for older reporting windows.

## Quantity definitions

- `order_quantity` sums each distinct `CRMVerifiedOrderItem.quantity` once within the relevant report group.
- `dispatch_quantity` sums actual IMS dispatch rows.
- Multiple partial dispatch rows for the same CRM item on the same date count that item's CRM quantity once in that daily group.
- The two measures remain independent. A dispatch quantity greater than or less than the CRM item quantity is valid; CRM order quantities are never changed.

## Replace and migrate

1. Stop Django server and workers.
2. Back up `backend/enterprise/`.
3. Replace only `backend/enterprise/` with this package's `enterprise/` folder.
4. Run:

```bash
python manage.py check
python manage.py makemigrations --check --dry-run
python manage.py migrate
python manage.py test enterprise
```

5. Run your existing API smoke test script with Owner and CRM tokens.
6. Test the dispatch page and confirm its JSON response has `count` and `results`.

Do not run a force sync merely to apply migrations. After tests pass, run the normal sync command when you are ready.

## Production database recommendation

The supplied project currently selects SQLite in `backend/settings.py`. SQLite can remain for local development, but for a high-concurrency system with hundreds of thousands or millions of dispatch rows, deploy PostgreSQL and configure `DATABASE_URL` through environment variables.

A safe settings pattern is included in `DATABASE_CONFIGURATION.txt`. Do not switch databases until you have a verified backup and a tested data migration plan. Changing `DATABASE_URL` does not copy existing SQLite data.

For PostgreSQL substring search, consider the optional `pg_trgm` indexes documented in `DATABASE_CONFIGURATION.txt`. They are intentionally not installed automatically because the same migration must also work on SQLite.

## Security

- `ADMIN`/superuser: Owner-level Enterprise access.
- `CRM`: only dispatch/revision rows whose original SS order is assigned to the logged-in CRM and whose verified order is also linked to that CRM.
- Integrations, sync controls, sync history, raw sheet rows, alerts and CRM-wide analytics remain Owner-only.
- The project has no Party model/primary key. API `party_id` remains `null`; do not invent one.
