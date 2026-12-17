"""Turning ticket folders in PRINT_ROOT_DIR into tickets and prints."""

import sqlite3
from datetime import datetime
from pathlib import Path

import click
from flask import current_app
from flask.cli import with_appcontext

from printqueue.database import get_db, insert_print, now_iso, touch_ticket, update_print_analysis
from printqueue.slicer import estimate_print, ticket_slicer_settings
from printqueue.ticket_files import build_ticket_url, find_ticket_data_file, load_ticket_metadata, scan_print_root

# Ticket columns copied from ticket-data.json as text.
SETTING_FIELDS = ("filament", "infill_density", "infill_pattern", "layer_height", "top_and_bottom_fill_pattern")


def folder_metadata(folder):
    return load_ticket_metadata(find_ticket_data_file(folder["directory"]))


def ticket_fields(folder, metadata):
    """The ticket columns that come from its folder and ticket-data.json."""
    ticket_id = folder["ticket_id"]
    try:
        external_ticket_id = int(metadata.get("request_id") or ticket_id)
    except (TypeError, ValueError):
        external_ticket_id = ticket_id
    return {
        "title": metadata.get("title") or f"TDX #{ticket_id} - {folder['title']}",
        "requester": metadata.get("requester") or metadata.get("username") or folder["username"],
        "username": metadata.get("username") or folder["username"],
        "external_ticket_id": external_ticket_id,
        "ticket_url": build_ticket_url(external_ticket_id),
        "responsible": metadata.get("responsible", ""),
        "description": metadata.get("description", ""),
        "requested_at": metadata.get("requested_at") or None,
        **{field: str(metadata.get(field, "")) for field in SETTING_FIELDS},
    }


def create_ticket_from_folder(db, folder, metadata):
    """Insert a new "received" ticket for a scanned folder."""
    ts = now_iso()
    values = {
        "id": folder["ticket_id"],
        **ticket_fields(folder, metadata),
        "status": "received",
        "created_at": ts,
        "updated_at": ts,
    }
    placeholders = ", ".join("?" * len(values))
    db.execute(f"INSERT INTO tickets ({', '.join(values)}) VALUES ({placeholders})", tuple(values.values()))


def find_imported_ticket(db, folder):
    row = db.execute("SELECT id FROM tickets WHERE external_ticket_id=?", (folder["ticket_id"],)).fetchone()
    return row["id"] if row else None


def reimport_active_tickets(db, root, log=print):
    """
    Refresh every ticket whose folder is directly in `root` (closed tickets in
    archive/ are left alone) from its ticket-data.json and model files.

    Kept as they are: ticket status, priority, notes and dates, and each
    print's status, quantity, copies completed and notes. Everything read
    from disk is refreshed: the ticket's details and print settings, and
    every print's estimate. Folders not imported yet are imported. Prints
    whose file is gone are reported, not deleted.
    """
    summary = {"updated_tickets": 0, "created_tickets": 0, "updated_prints": 0,
               "added_prints": 0, "missing_files": [], "errors": []}

    for folder in scan_print_root(root):
        metadata = folder_metadata(folder)
        tid = find_imported_ticket(db, folder)
        if tid:
            fields = ticket_fields(folder, metadata)
            set_clause = ", ".join(f"{col}=?" for col in fields)
            db.execute(f"UPDATE tickets SET {set_clause} WHERE id=?", (*fields.values(), tid))
            summary["updated_tickets"] += 1
            log(f"Ticket {tid}: updated")
        else:
            create_ticket_from_folder(db, folder, metadata)
            tid = folder["ticket_id"]
            summary["created_tickets"] += 1
            log(f"Ticket {tid}: imported")

        settings = ticket_slicer_settings(db, tid)
        known = {p["filename"]: p["id"] for p in db.execute("SELECT id, filename FROM prints WHERE ticket_id=?", (tid,))}
        for path in folder["files"]:
            log(f"  estimating {path.name}")
            analysis = estimate_print(path, settings)
            if path.name in known:
                update_print_analysis(db, known.pop(path.name), analysis, filepath=str(path))
                summary["updated_prints"] += 1
            else:
                insert_print(db, tid, path, analysis, quantity=metadata.get("number_of_prints", 1))
                summary["added_prints"] += 1
            if analysis.get("error"):
                summary["errors"].append({"ticket_id": tid, "file": path.name, "error": analysis["error"]})

        for filename in known:
            summary["missing_files"].append({"ticket_id": tid, "file": filename})
            log(f"  {filename} is no longer in the folder (left as is)")

        touch_ticket(db, tid)
        db.commit()  # per ticket, so an interrupted run keeps the tickets it finished

    return summary


def backup_database(db, db_path):
    """Copy the database beside itself as <name>.backup-<time>.db and return the copy's path."""
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    backup_path = Path(db_path).with_name(f"{Path(db_path).stem}.backup-{stamp}.db")
    with sqlite3.connect(backup_path) as backup:
        db.backup(backup)
    backup.close()
    return backup_path


@click.command("reimport")
@click.option("--no-backup", is_flag=True, help="Skip copying the database first.")
@with_appcontext
def reimport_command(no_backup):
    """Refresh active tickets from their folders, keeping every status."""
    root = current_app.config["PRINT_ROOT_DIR"]
    if not root or not Path(root).is_dir():
        raise click.ClickException(f"PRINT_ROOT_DIR is not a folder: {root}")
    if not current_app.config["PRUSA_SLICER_PATH"]:
        click.echo("Warning: PRUSA_SLICER_PATH is not set, so estimates will be rough geometry guesses.")

    db = get_db()
    if not no_backup:
        click.echo(f"Backed up the database to {backup_database(db, current_app.config['DB_PATH'])}")

    summary = reimport_active_tickets(db, root, log=click.echo)
    click.echo(
        f"\nUpdated {summary['updated_tickets']} tickets and {summary['updated_prints']} prints; "
        f"imported {summary['created_tickets']} new tickets and {summary['added_prints']} new prints."
    )
    for missing in summary["missing_files"]:
        click.echo(f"Not in folder, left as is: ticket {missing['ticket_id']}, {missing['file']}")
    for error in summary["errors"]:
        click.echo(f"Estimate failed: ticket {error['ticket_id']}, {error['file']}: {error['error']}")
