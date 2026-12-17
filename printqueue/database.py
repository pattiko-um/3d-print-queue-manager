"""SQLite access and the shapes tickets and prints are returned in."""

import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

from flask import current_app, g


def get_db():
    """The request's database connection, opened on first use."""
    if "db" not in g:
        g.db = sqlite3.connect(str(current_app.config["DB_PATH"]), detect_types=sqlite3.PARSE_DECLTYPES)
        g.db.row_factory = sqlite3.Row
        g.db.execute("PRAGMA journal_mode=WAL")
        g.db.execute("PRAGMA foreign_keys=ON")
    return g.db


def close_db(exc=None):
    db = g.pop("db", None)
    if db:
        db.close()


def now_iso():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def row_to_dict(row):
    return dict(row) if row else None


# ---------------------------------------------------------------------------
# Prints
# ---------------------------------------------------------------------------

# prints columns that come straight from an estimator result of the same name.
ANALYSIS_COLUMNS = [
    "size_x_mm", "size_y_mm", "size_z_mm", "volume_mm3", "triangle_count",
    "has_overhangs", "overhang_area_mm2", "support_vol_mm3",
    "layer_count", "filament_length_m", "filament_mass_g",
    "time_minutes", "time_formatted",
]


def analysis_values(analysis):
    """Map an estimator result onto the prints table's columns."""
    values = {col: analysis.get(col) for col in ANALYSIS_COLUMNS}
    values["config_json"] = json.dumps(analysis["config"]) if analysis.get("config") else None
    values["issues_json"] = json.dumps(analysis["issues"]) if analysis.get("issues") else None
    values["parse_error"] = analysis.get("error")
    return values


def insert_print(db, ticket_id, filepath, analysis, **extra):
    """Add a to-do print with its analysis. `extra` sets other columns, e.g. quantity."""
    ts = now_iso()
    values = {
        "ticket_id": ticket_id,
        "filename": Path(filepath).name,
        "filepath": str(filepath),
        "status": "to_do",
        **analysis_values(analysis),
        "created_at": ts,
        "updated_at": ts,
        **extra,
    }
    placeholders = ", ".join("?" * len(values))
    db.execute(f"INSERT INTO prints ({', '.join(values)}) VALUES ({placeholders})", tuple(values.values()))


def update_print_analysis(db, print_id, analysis, **extra):
    """Replace a print's analysis. `extra` sets other columns, e.g. status."""
    values = {**analysis_values(analysis), "updated_at": now_iso(), **extra}
    set_clause = ", ".join(f"{col}=?" for col in values)
    db.execute(f"UPDATE prints SET {set_clause} WHERE id=?", (*values.values(), print_id))


def touch_ticket(db, ticket_id):
    db.execute("UPDATE tickets SET updated_at=? WHERE id=?", (now_iso(), ticket_id))


# ---------------------------------------------------------------------------
# Tickets
# ---------------------------------------------------------------------------

def normalize_ticket_status(ticket):
    """Map statuses from older versions of the app onto the current ones."""
    if not ticket:
        return ticket
    if ticket.get("status") in ("delivered", "archived"):
        ticket["status"] = "closed"
    if ticket.get("status") == "closed" and not ticket.get("closed_at"):
        ticket["closed_at"] = ticket.get("updated_at")
    if not ticket.get("closed_at") and ticket.get("archived_at"):
        ticket["closed_at"] = ticket.get("archived_at")
    return ticket


def print_totals(prints):
    """Copies, time and filament for a ticket: in total and still to print."""
    totals = {
        "print_count": 0,
        "total_time_minutes": 0,
        "total_filament_g": 0,
        "remaining_prints": 0,
        "remaining_time_minutes": 0,
        "remaining_filament_g": 0,
    }
    for p in prints:
        copies = p["quantity"] or 1
        minutes = p["time_minutes"] or 0
        grams = p["filament_mass_g"] or 0
        totals["print_count"] += copies
        totals["total_time_minutes"] += minutes * copies
        totals["total_filament_g"] += grams * copies
        if p["status"] != "complete":
            left = copies - (p["quantity_completed"] or 0)
            totals["remaining_prints"] += left
            totals["remaining_time_minutes"] += minutes * left
            totals["remaining_filament_g"] += grams * left
    return totals


def ticket_with_prints(db, ticket_id):
    """A ticket with its full prints and totals, as the detail view needs it."""
    ticket = normalize_ticket_status(row_to_dict(db.execute("SELECT * FROM tickets WHERE id=?", (ticket_id,)).fetchone()))
    if not ticket:
        return None
    prints = [row_to_dict(r) for r in db.execute("SELECT * FROM prints WHERE ticket_id=? ORDER BY id", (ticket_id,))]
    for p in prints:
        config_json = p.pop("config_json", None)
        issues_json = p.pop("issues_json", None)
        if config_json:
            p["config"] = json.loads(config_json)
        if issues_json:
            p["issues"] = json.loads(issues_json)
    ticket["prints"] = prints
    ticket.update(print_totals(prints))
    return ticket
