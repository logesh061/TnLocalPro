# Operations: backups and restore

## What is backed up
`python3 -m website.backup` writes one snapshot to `data/backups/scheduled/snapshot-YYYYMMDD-HHMMSS/`:
- `enquiries.db`: a consistent copy of the customer database (safe while the apps run), integrity-checked.
- `uploads/`: every enquiry photo the database references (hard-linked when possible).
- `manifest.json`: database checksum, schema version, photo counts (no customer data).

The newest 14 snapshots are kept (`--keep N`). `data/backups/scheduled/status.json` records the last success and failure.
The scraper database (`tnscrap.db`) is not part of this; it is backed up automatically before each schema upgrade.

## Schedule (not installed automatically)
systemd user timer:
```
mkdir -p ~/.config/systemd/user
cp deploy/tnlocalpro-backup.* ~/.config/systemd/user/
systemctl --user daemon-reload
systemctl --user enable --now tnlocalpro-backup.timer
systemctl --user list-timers tnlocalpro-backup.timer
```
Or cron: `30 2 * * * cd /home/developer/TnScrap && python3 -m website.backup`

## Knowing it works
Failures are logged to `logs/backup.log` (and the systemd journal) with the stage that failed, and the command exits 1.
`python3 -m website.backup --check` exits 2 if the newest snapshot is missing, older than 36 hours or fails its checksum; run it from monitoring.

## Restore
1. Stop the website and admin.
2. Keep the current files: `mv data/enquiries.db data/enquiries.db.broken` (and its `-wal`/`-shm` files).
3. `cp data/backups/scheduled/<snapshot>/enquiries.db data/enquiries.db`
4. `cp -n data/backups/scheduled/<snapshot>/uploads/* data/enquiry_uploads/`
5. Start the apps; check an enquiry and its photos.

## Not covered
Snapshots sit on the same disk and are not encrypted. Copy `data/backups/scheduled/` to another machine or encrypted storage; a disk failure would otherwise lose both.
