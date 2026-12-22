# FG IMS Large Excel Import

## What changed
- `POST /api/fg-ims/dispatches/legacy-import/` now only stores the uploaded workbook and queues a database-backed import job. It no longer parses 200k rows inside the Gunicorn request.
- `GET /api/fg-ims/dispatches/legacy-import/<job_id>/` returns server-side row progress and the final import summary.
- `run_legacy_import_worker` processes the workbook in bounded 500-row batches and commits each batch independently.
- The existing External ID upsert rule, dispatch/IN/OUT sign conventions, zero-quantity rows, and repeated IN/OUT row disambiguation are retained.

## Deploy
1. Replace the backend `fg_ims` app folder with this folder.
2. Run `python manage.py migrate` once after deployment.
3. In Render Shell, run `python manage.py run_legacy_import_worker` and keep that worker session running while imports are expected. If the balance refresh worker is also needed, run it in a separate shell session.
4. Replace the frontend `src/fg_ims` folder with the frontend ZIP contents and deploy the frontend.
5. Keep the existing Gunicorn start command unchanged.

## Notes
- The upload percentage measures transfer to the server. The second progress percentage is based on worksheet rows scanned and is updated by the worker.
- The worker must be running; otherwise uploaded jobs remain queued as PENDING.
- This removes the long Excel-processing work from Gunicorn. Actual maximum workbook size and total processing time still depend on Render memory, available storage, and database capacity.
- The uploaded workbook is saved using Django's configured default file storage. For multiple web instances, configure shared persistent storage accessible to both the web process and worker.
