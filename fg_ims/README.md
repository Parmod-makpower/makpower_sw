# FG IMS update

## Replace
Replace only the existing `backend/fg_ims/` folder with this folder. Keep the main backend settings, credentials, `.env`, and other Django apps unchanged.

## Database
Run from the backend directory:

```bash
python manage.py migrate fg_ims
python manage.py check
python manage.py test fg_ims
python manage.py rebuild_crm_order_balances
```

The balance command performs a one-time reconciliation of `CRMVerifiedOrderItem.balance` using all FG IMS dispatch lines. New dispatches keep the affected item balance updated automatically.

## Google Sheets
Dispatch rows append to the `Main FG` worksheet in `settings.SHEET_ID_NEW` with columns:

1. Dispatch date (`YYYY-MM-DD`)
2. Product name
3. Negative dispatch quantity
4. `CRM-AP<CRMVerifiedOrder.id>@crm-ap<CRMVerifiedOrderItem.id>@<Excel date-time serial>`
5. Party name

For example, CRM code `AM-AP`, verified order ID `20`, and CRM item ID `154` produce an ID beginning `AM-AP20@am-ap154@...`.

The code uses the existing `products.utils.write_to_sheet` helper and existing backend Google credentials. No credentials or environment files are included in this FG IMS folder. Ensure the Google service account has Editor access to the spreadsheet and the worksheet tab is exactly `Main FG`.

Dispatch is committed to the database before Google Sheets is called. A sheet failure does not delete the dispatch; the API returns `sheet_sync_error`, and the Dispatch Register offers a retry action.
