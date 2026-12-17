# 3D Print Queue Manager

Allows users to manage 3D print requests in a shared queue. Users can create a ticket, associate .STL files with the ticket, receive estimates for print duration and filament use based on standard configurations, and manage ticket statuses.

Built with Python, with a Flask/SQLite backend and vanilla JS/CSS/HTML frontend.

## Setup

### Prerequisites
- Python 3.8+
- PrusaSlicer (used to estimate print time and filament)
- Dependencies: `pip install -r requirements.txt`

### Environment Configuration
Create a `.env` file in the project root with:

```bash
PRINT_ROOT_DIR="/path/to/print/directory"
PRUSA_SLICER_PATH="/path/to/PrusaSlicer.exe"  # or .app on macOS
```

### Database Initialization

The database uses SQLite with a migration system. Migrations live in `/db/migrations/` as SQL files.

**First run:**
```bash
python app.py
```

The app automatically creates `/db/printqueue.db` and applies all unapplied migrations from `/db/migrations/`.

**Reset database:**
```bash
rm db/printqueue.db
python app.py
```

### Creating a Database Migration

1. Create a new SQL file in `/db/migrations/` with the naming pattern `NNNN_description.sql` (e.g., `0002_add_priority_field.sql`).
2. Write your SQL changes in the file:

```sql
-- 0002_add_priority_field.sql
-- Add priority field to tickets if not present

BEGIN TRANSACTION;

ALTER TABLE tickets ADD COLUMN priority INTEGER NOT NULL DEFAULT 0;

COMMIT;
```

3. On next app startup, the migration runner automatically applies all unapplied migrations and records them in the `migrations` table.

**Important:** Each migration file is applied exactly once. If you need to undo a migration, create a new migration that reverses it.

## Running

```bash
python app.py
```

Server runs at `http://localhost:5000`

Flask's debug mode (auto-reload and in-browser debugger) is off by default. Turn it on for local development only:

```bash
FLASK_DEBUG=1 python app.py
```

## Reimporting active tickets

To refresh tickets already in the database after an import or estimate fix:

```bash
flask --app app reimport
```

This updates every ticket whose folder is directly in `PRINT_ROOT_DIR`. Closed tickets in `archive/` are left alone. From `ticket-data.json` it refreshes the requester, title, description and print settings, and it re-estimates every model file. Folders that haven't been imported yet are imported.

It keeps everything set in the app: ticket status, priority and notes, and each print's status, quantity, completed copies and notes. Prints whose file has left the folder are listed, not deleted; use "Scan for updates" on the ticket to remove them.

The database is first copied to `db/printqueue.backup-<time>.db` (skip with `--no-backup`). Each ticket is saved as it finishes, and estimating with PrusaSlicer takes a few seconds per file.

## Testing

```bash
pytest
```

Most tests run against real tickets in `tests/data/` (one folder per ticket, laid out like `PRINT_ROOT_DIR`, each with a `ticket-data.json`). That folder is gitignored because it holds real ticket data, so tests that need it are skipped when it's missing. Tests marked `slicer` also need PrusaSlicer at `PRUSA_SLICER_PATH`, and are skipped without it.

## Project Structure

```
.
├── app.py                 # Entry point: python app.py
├── index.html             # Frontend entry
├── requirements.txt       # Python dependencies
├── printqueue/            # The Flask app
│   ├── __init__.py        # create_app(): config from .env, routes
│   ├── tickets.py         # Ticket routes, folder import, scan for updates, stats
│   ├── prints.py          # Print routes: quantities, re-analyze, open in PrusaSlicer
│   ├── database.py        # SQLite connection, saving estimates, ticket totals
│   ├── slicer.py          # Estimates, and PrusaSlicer config from ticket settings
│   └── ticket_files.py    # Ticket folders, archive/, ticket-data.json
├── estimators/            # STL / 3MF / STP / .bgcode estimators (PrusaSlicer CLI)
├── db/
│   ├── init_db.py         # Migration runner
│   ├── printqueue.db      # SQLite database (created on first run)
│   └── migrations/        # SQL migration files
├── prusa_configs/
│   └── default.ini        # PrusaSlicer config
├── static/
│   ├── app.js
│   └── style.css
└── tests/
    ├── conftest.py        # Fixtures over tests/data
    └── data/              # Real ticket folders (gitignored)
```

## Features

- **Ticket Management:** Create, edit, delete, and move tickets across statuses.
- **Print File Analysis:** Automatically estimates print time, filament use, and detects issues via PrusaSlicer.
- **Quantity Tracking:** Track multiple copies per print and completion progress.
- **Directory Scanning:** Import new tickets from a shared print directory structure.
- **Config Export:** PrusaSlicer configs can be loaded when opening prints.

Work in progress.