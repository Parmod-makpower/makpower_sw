# FG IMS

## Balance design
- `CRMVerifiedOrderItem.balance` is the only balance field used by FG IMS.
- No opening-balance model/table is created.
- When an approved order is punched, its item balance is rebuilt as `quantity + SUM(FGTransaction.signed_quantity for DISPATCH)`.
- Dispatch rows are stored as negative quantities. Partial dispatch and over-dispatch are allowed; a negative balance is valid.
- Historical Google Sheet dispatches and software dispatches are both included in the calculation after import. Re-importing the same external ID does not create duplicates.
- Run `python manage.py refresh_crm_balances` once after replacing this app to repair all existing CRM item balances and rebuild recent pending inbox markers. Run it again after a full historical import if required.

## Transactions and import
- `FGTransaction` is the unified movement table for DISPATCH, IN and OUT.
- Dispatch and OUT quantities are negative; IN quantities are positive.
- External ID is the unique upsert key: unchanged rows are not rewritten, changed rows are updated, and missing IDs are created.
- Excel import is streamed in batches and accepts the columns `Date, Item Name, Stock, ID, Party`; it detects the data worksheet even when the Instructions tab is active, validates each row, and returns up to 100 row errors. The browser must generate the multipart boundary (the frontend intentionally does not set `Content-Type` manually).
- Excel import, template download and full export are ADMIN-only at both API and UI levels.

## Permissions and pages
- Dispatch Inbox is limited to approved, punched orders verified within the last 45 calendar days.
- CRM users see their own DISPATCH records plus IN/OUT movements in the unified register. ADMIN and other authorized FG IMS roles retain their existing visibility. Edit/delete is restricted to ADMIN and the owning CRM.
- Dispatch Register contains DISPATCH, IN and OUT transactions. IN/OUT entry page is only for creating stock movement entries; it does not duplicate the register.
- CRM Orders Intelligence and Not In Stock reporting are removed from this FG IMS module.
- Overview contains daily dispatch trend, top moving products, party performance, CRM performance and latest transaction activity.

## Database safety
- This app update does not add, remove or alter any Django model fields/tables, so it does not require a new FG IMS migration.
- Do not reset or modify `orders` or `products` migrations. Do not run `migrate fg_ims zero`.
- Keep a database backup before replacing the app and running the balance refresh command.

## Install
1. Back up `db.sqlite3`.
2. Replace only `backend/fg_ims` with this folder.
3. Replace only `frontend/src/fg_ims` with the frontend folder.
4. Run `python manage.py check`.
5. Run `python manage.py makemigrations --check --dry-run fg_ims` (it should report no changes).
6. Run `python manage.py migrate` only if other already-pending migrations are expected; this FG IMS update adds none.
7. Import the historical Main FG Excel file through ADMIN's Dispatch Register.
8. Run `python manage.py refresh_crm_balances` to rebuild every CRM item balance and the recent dispatch inbox.
9. Run `python manage.py test fg_ims`.

Root URL include remains `path("api/fg-ims/", include("fg_ims.urls"))`.


## Dispatch access configuration
- User-to-location assignments are maintained in `location_access.py`.
- `DIS0001` is assigned to Delhi and `DIS0002` to Mumbai in the supplied configuration.
- `CRM0001` and `CRM0004`, plus ADMIN, can access both locations and manage Dispatch Register transactions.
- `DIS0001` and `PUR0001` are restricted to IN movements; ADMIN and CRM retain IN/OUT.
- Dispatch rows append the location in the next Google Sheet column after Party.
