# Daily MEGA data backup — market-engine-v5

## Schedule and destination

- Runs Monday–Friday at **16:00 Asia/Kolkata** when both backup feature flags are enabled.
- Source: the complete project `data/` directory.
- Local staging: `backups/` (outside `data/`).
- Archive: `backups/YYYYMMDD_data.zip`.
- MEGA destination: `engine_v5/YYYYMMDD_data.zip`.
- Status: MongoDB `UPSTOX_APP_V2.daily_backup_state` plus a local JSON receipt in `backups/`.

## Verification and cleanup order

1. Build the ZIP from the full `data/` tree.
2. Test the ZIP archive and calculate its byte size and local SHA-256.
3. Upload to MEGA, creating `engine_v5` if it does not exist.
4. Re-read MEGA's file listing and require the exact filename and exact byte size.
5. Persist a local receipt and MongoDB status.
6. Only after successful remote verification, remove records whose market date matches the backed-up date from `data/live_feed`, and remove recovery sidecars whose `working_minute.session_date` matches that date.

The cleanup deliberately preserves historical candle rows from other dates, instrument manifests, other-date recovery sidecars, and data outside `data/live_feed`. It does not delete the `data/` directory. The ZIP and receipt remain in `backups/`.

If ZIP creation, MEGA upload, or remote verification fails, the service records the failure and **does not clean local source data**. The staged ZIP is retained for inspection/retry. A retry only targets that date's filename; archives from previous dates are not deleted.

## Environment

Set these values in the deployment's `.env`:

```dotenv
DAILY_BACKUP_ENABLED=true
DAILY_BACKUP_HOUR=16
DAILY_BACKUP_MINUTE=0
DAILY_BACKUP_DAYS=mon-fri
DAILY_BACKUP_STAGING_DIR=backups
DAILY_BACKUP_CLEANUP_SESSION_DATA=true
MEGA_ENABLED=true
MEGA_EMAIL=your-mega-account-email
MEGA_PASSWORD=your-mega-account-password
MEGA_BACKUP_ROOT=engine_v5
DAILY_BACKUP_MONGO_DB=UPSTOX_APP_V2
DAILY_BACKUP_STATE_COLLECTION=daily_backup_state
```

Install the existing dependency with `pip install -r requirements.txt`.

## Manual retry

Use the existing authenticated `POST /admin/daily-backup-run` endpoint. Check `GET /admin/daily-backup-status` for filename, remote path, size, SHA-256, upload verification, and cleanup status.

## Operational safety

- `isolation_v1` is not modified by this implementation.
- The existing startup/daily transient-folder cleanup continues to protect `data/`.
- Session cleanup is narrowly scoped to date-stamped live-feed candle rows and matching recovery sidecars.
- Review the local receipt and MongoDB state after the first production run. MEGA verification is filename + byte-size; SHA-256 is calculated locally and recorded in the receipt.
