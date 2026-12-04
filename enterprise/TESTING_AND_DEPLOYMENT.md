# Optimized Enterprise backend — deployment checklist

## Safe replacement

- Stop Django server/workers.
- Back up `backend/enterprise/`.
- Replace only `backend/enterprise/` with the supplied folder.
- Do not replace your `.env`, database, credentials, or other apps.

## Apply the migration

```bash
python manage.py check
python manage.py makemigrations --check --dry-run
python manage.py migrate
python manage.py test enterprise
```

The migration adds indexes only; it does not delete or rewrite dispatch rows.

## API smoke tests

Use valid Bearer tokens.

Owner:
- `GET /api/enterprise/dispatch-records/?days=30&page=1&page_size=50`
- `GET /api/enterprise/dashboard/overview/?days=30`
- `GET /api/enterprise/dashboard/daily/?days=30&page=1&page_size=50`
- `GET /api/enterprise/dashboard/analytics/?group_by=party&days=90&page=1&page_size=50`
- `GET /api/enterprise/revisions/?page=1&page_size=50`
- `GET /api/enterprise/alerts/?page=1&page_size=50`

CRM:
- `GET /api/enterprise/dispatch-records/?days=30&page=1&page_size=50` must return only assigned records.
- `GET /api/enterprise/revisions/?page=1&page_size=50` must return only assigned revisions.
- Integrations, sync history, raw records, alerts and CRM-wide analytics must return 403.

List endpoints now return `{count, next, previous, results}`. The matching updated frontend handles this shape.

## Verify actual performance

Test with a staging copy of production-sized data, not with only five sample rows:

- 10k dispatch rows
- 100k dispatch rows
- 1m dispatch rows
- Concurrent Owner and CRM dashboard requests
- Search by order ID, party and product
- First, middle and last dispatch pages

Record API response times and database CPU/IO. This package has been syntax-checked, but a full Django runtime test could not be executed in the packaging environment because Django is not installed there. Run the commands above in your project virtual environment before deploying.

## Database note

The uploaded project settings select SQLite. For production at this scale, use PostgreSQL with `DATABASE_URL`, connection reuse and a proper backup/restore plan. See `DATABASE_CONFIGURATION.txt`. Never point a live production app at a new empty database URL.

## Business rule

CRM order quantity and IMS dispatch quantity are separate measures. Do not cap dispatch quantity to CRM quantity, and do not treat their difference as an error.
