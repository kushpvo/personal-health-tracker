# Local development checks

Use Python 3.12 and Node 22. CI and Docker use those versions. Poppler (`pdfinfo`, `pdftotext`, `pdftoppm`) and Tesseract are needed for the local extraction integration tests.

```sh
python3.12 -m venv backend/.venv
backend/.venv/bin/python -m pip install -r backend/requirements.txt
PYTHONPATH=backend backend/.venv/bin/python -m pytest backend/tests -q

cd frontend
npm ci
npm run lint
npm run build
```

Pytest uses an isolated SQLite database and temporary upload directories. Start the app separately with a generated signing key of at least 32 characters and your normal development data directory. See the [README](README.md) for app startup commands.

From the root, `docker build -t personal-health-tracker:verify .` verifies the image locally. Pull request CI runs backend tests, lint, the TypeScript build, and a container build without pushing an image. GitHub branch protection controls whether checks are required to merge.

## Staged v2 work

Use a fresh destination for each staged database. The initializer refuses an existing legacy database and leaves it untouched.

```sh
PYTHONPATH=backend backend/.venv/bin/python -m app.db.v2_schema --database /tmp/tracker-v2-dev.sqlite
PYTHONPATH=backend backend/.venv/bin/python -m app.db.seed_audit --format json
PYTHONPATH=backend backend/.venv/bin/python -m app.db.v2_seed_validate path/to/manifest.json
```

The approved-manifest validator uses an isolated in-memory database. It accepts `--baseline` for previous manifests and can emit `--format json`. The v2 services and seed importer are exercised by tests while the existing app continues to use the legacy tables. The [architecture contract](ARCHITECTURE.md) defines the staged API and the [implementation plan](improvements.md) tracks cutover prerequisites.

For a staged database with uploaded documents, run the backup tool from the repository root with explicit paths.

```sh
export PYTHONPATH=backend
backend/.venv/bin/python -m app.db.v2_backup_cli create --database PATH --storage-root DIR --archive NEW.zip
backend/.venv/bin/python -m app.db.v2_backup_cli verify --archive BACKUP.zip
backend/.venv/bin/python -m app.db.v2_backup_cli restore --archive BACKUP.zip --destination NEW_DIR
```

Restore creates `database.sqlite3` and `storage/` under a new directory, and refuses existing destinations. Keep environment settings and the signing secret in your deployment's separate configuration store.
