"""Ticket routes, including importing tickets from the shared print folder."""

import json
from datetime import datetime

from flask import Blueprint, Response, current_app, jsonify, request, stream_with_context

from printqueue.database import (
    get_db, insert_print, normalize_ticket_status, now_iso, print_totals, row_to_dict,
    ticket_with_prints, touch_ticket, update_print_analysis,
)
from printqueue.slicer import estimate_print, ticket_slicer_settings
from printqueue.ticket_files import (
    build_ticket_url, find_ticket_data_file, find_ticket_directory, list_model_files,
    load_ticket_metadata, move_ticket_directory, scan_print_root,
)

bp = Blueprint("tickets", __name__, url_prefix="/api")

# Older frontend status names, mapped onto the values the database allows.
STATUS_ALIASES = {
    "awaiting_filament": "awaiting_input",
    "in_progress": "in_process",
    "todo": "queued",
    "done": "complete",
    "delivered": "closed",
    "archived": "closed",
}


def print_root():
    return current_app.config["PRINT_ROOT_DIR"]


@bp.get("/tickets")
def list_tickets():
    db = get_db()
    tickets = []
    for row in db.execute("SELECT * FROM tickets ORDER BY priority DESC, id DESC").fetchall():
        t = normalize_ticket_status(row_to_dict(row))
        prints = db.execute(
            "SELECT id, filename, status, time_minutes, filament_mass_g, quantity, quantity_completed, issues_json "
            "FROM prints WHERE ticket_id=? ORDER BY created_at DESC, id DESC",
            (t["id"],),
        ).fetchall()
        t["prints"] = [
            {k: p[k] for k in ("id", "filename", "status", "quantity", "quantity_completed")}
            for p in prints
        ]
        t.update(print_totals(prints))
        t["issues"] = _collect_issues(prints)
        tickets.append(t)
    return jsonify(tickets)


def _collect_issues(prints):
    issues = set()
    for p in prints:
        if not p["issues_json"]:
            continue
        try:
            parsed = json.loads(p["issues_json"])
        except json.JSONDecodeError:
            issues.add(str(p["issues_json"]))
            continue
        if isinstance(parsed, list):
            issues.update(str(item) for item in parsed if item)
    return sorted(issues)


@bp.post("/tickets")
def create_ticket():
    data = request.json or {}
    if not data.get("title"):
        return jsonify({"error": "title is required"}), 400

    ts = now_iso()
    external_ticket_id = data.get("external_ticket_id")
    db = get_db()
    cur = db.execute(
        "INSERT INTO tickets (title, requester, username, external_ticket_id, ticket_url, notes, status, priority, created_at, updated_at) "
        "VALUES (?,?,?,?,?,?,?,?,?,?)",
        (data["title"], data.get("requester", ""), data.get("username", ""),
         external_ticket_id, build_ticket_url(external_ticket_id) if external_ticket_id else None,
         data.get("notes", ""), data.get("status", "received"), data.get("priority", 0), ts, ts),
    )
    db.commit()
    return jsonify(ticket_with_prints(db, cur.lastrowid)), 201


@bp.get("/tickets/<int:tid>")
def get_ticket(tid):
    ticket = ticket_with_prints(get_db(), tid)
    if not ticket:
        return jsonify({"error": "not found"}), 404
    return jsonify(ticket)


@bp.patch("/tickets/<int:tid>")
def update_ticket(tid):
    data = request.json or {}
    updates = {k: v for k, v in data.items() if k in {"title", "requester", "notes", "status", "priority"}}
    if not updates:
        return jsonify({"error": "nothing to update"}), 400

    db = get_db()
    current = db.execute("SELECT external_ticket_id FROM tickets WHERE id=?", (tid,)).fetchone()
    if not current:
        return jsonify({"error": "not found"}), 404

    if "status" in updates:
        updates["status"] = STATUS_ALIASES.get(updates["status"], updates["status"])
        updates["closed_at"] = now_iso() if updates["status"] == "closed" else None
    updates["updated_at"] = now_iso()
    set_clause = ", ".join(f"{k}=?" for k in updates)
    db.execute(f"UPDATE tickets SET {set_clause} WHERE id=?", (*updates.values(), tid))
    db.commit()

    if "status" in updates:
        try:
            move_ticket_directory(print_root(), current["external_ticket_id"] or tid, updates["status"])
        except OSError as exc:
            print(f"Warning: failed to move ticket directory for ticket {tid}: {exc}")

    return jsonify(ticket_with_prints(db, tid))


@bp.delete("/tickets/<int:tid>")
def delete_ticket(tid):
    db = get_db()
    db.execute("DELETE FROM tickets WHERE id=?", (tid,))
    db.commit()
    return jsonify({"deleted": tid})


@bp.get("/stats")
def stats():
    db = get_db()
    tickets = dict(db.execute("SELECT status, COUNT(*) FROM tickets GROUP BY status").fetchall())
    prints = dict(db.execute("SELECT status, SUM(COALESCE(quantity, 1)) FROM prints GROUP BY status").fetchall())
    total_time, total_filament = db.execute(
        "SELECT SUM(COALESCE(time_minutes, 0) * COALESCE(quantity, 1)), "
        "       SUM(COALESCE(filament_mass_g, 0) * COALESCE(quantity, 1)) FROM prints"
    ).fetchone()
    return jsonify({
        "tickets": tickets,
        "prints": prints,
        "total_time_minutes": total_time or 0,
        "total_filament_g": total_filament or 0,
    })


# ---------------------------------------------------------------------------
# The shared print folder
# ---------------------------------------------------------------------------

def _create_ticket_from_folder(db, folder):
    """Insert a ticket for a scanned folder, filled from its ticket-data.json. Returns the metadata."""
    ticket_id = folder["ticket_id"]
    metadata = load_ticket_metadata(find_ticket_data_file(folder["directory"]))
    try:
        external_ticket_id = int(metadata.get("request_id") or ticket_id)
    except (TypeError, ValueError):
        external_ticket_id = ticket_id

    ts = now_iso()
    values = {
        "id": ticket_id,
        "title": metadata.get("title") or f"TDX #{ticket_id} - {folder['title']}",
        "requester": metadata.get("requester") or metadata.get("username") or folder["username"],
        "username": metadata.get("username") or folder["username"],
        "external_ticket_id": external_ticket_id,
        "ticket_url": build_ticket_url(external_ticket_id),
        "status": "received",
        "created_at": ts,
        "updated_at": ts,
        "responsible": metadata.get("responsible", ""),
        "description": metadata.get("description", ""),
        **{field: str(metadata.get(field, "")) for field in (
            "filament", "infill_density", "infill_pattern", "layer_height", "top_and_bottom_fill_pattern")},
    }
    placeholders = ", ".join("?" * len(values))
    db.execute(f"INSERT INTO tickets ({', '.join(values)}) VALUES ({placeholders})", tuple(values.values()))
    db.commit()
    return metadata


@bp.post("/import-from-directory")
def import_from_directory():
    """
    Create tickets for folders in PRINT_ROOT_DIR that aren't imported yet,
    streaming progress as NDJSON. Already-imported folders are skipped, not updated.
    """
    folders = scan_print_root(print_root())

    def emit(obj):
        return json.dumps(obj) + "\n"

    def generate():
        db = get_db()
        result = {
            "created_tickets": 0,
            "updated_tickets": 0,
            "skipped_tickets": 0,
            "added_prints": 0,
            "errors": [],
            "tickets": [],
            "files_processed": [],
        }
        yield emit({"type": "start", "message": "Scanning for new ticket directories..."})

        for folder in folders:
            ticket_id = folder["ticket_id"]
            yield emit({"type": "ticket", "ticket_id": ticket_id})

            if db.execute("SELECT 1 FROM tickets WHERE external_ticket_id=?", (ticket_id,)).fetchone():
                result["skipped_tickets"] += 1
                yield emit({"type": "ticket", "ticket_id": ticket_id, "status": "skipped"})
                continue

            metadata = _create_ticket_from_folder(db, folder)
            result["created_tickets"] += 1
            settings = ticket_slicer_settings(db, ticket_id)

            for path in folder["files"]:
                processed = {"filename": path.name, "status": "processing", "path": str(path), "ticket_id": ticket_id}
                result["files_processed"].append(processed)
                yield emit({"type": "file", "ticket_id": ticket_id, "filename": path.name, "status": "processing"})

                analysis = estimate_print(path, settings)
                insert_print(db, ticket_id, path, analysis, quantity=metadata.get("number_of_prints", 1), quantity_completed=0)
                db.commit()
                result["added_prints"] += 1
                processed["status"] = "error" if analysis.get("error") else "completed"
                if analysis.get("error"):
                    result["errors"].append({"file": path.name, "error": analysis["error"]})
                yield emit({"type": "file", "ticket_id": ticket_id, "filename": path.name, "status": processed["status"]})

            touch_ticket(db, ticket_id)
            db.commit()
            result["tickets"].append(ticket_with_prints(db, ticket_id))

        yield emit({"type": "summary", "summary": result})

    return Response(stream_with_context(generate()), mimetype="application/x-ndjson")


def _modified_since(path, timestamp):
    """True if the file changed after `timestamp` (an ISO time from the database)."""
    if not timestamp:
        return True
    return path.stat().st_mtime > datetime.fromisoformat(timestamp.replace("Z", "+00:00")).timestamp()


@bp.post("/tickets/<int:tid>/scan-for-updates")
def scan_ticket_for_updates(tid):
    """
    Sync a ticket's prints with the model files in its folder:
    new files are added, changed files are re-estimated and moved back
    to "to_do", and prints whose file is gone are deleted.
    """
    db = get_db()
    ticket = db.execute("SELECT external_ticket_id FROM tickets WHERE id=?", (tid,)).fetchone()
    if not ticket:
        return jsonify({"error": "ticket not found"}), 404
    if not ticket["external_ticket_id"]:
        return jsonify({"error": "ticket has no external ID"}), 400

    ticket_dir = find_ticket_directory(print_root(), ticket["external_ticket_id"])
    if not ticket_dir:
        return jsonify({"error": "ticket directory not found"}), 404

    settings = ticket_slicer_settings(db, tid)
    disk_files = {f.name: f for f in list_model_files(ticket_dir)}
    existing = {p["filename"]: p for p in db.execute(
        "SELECT id, filename, updated_at FROM prints WHERE ticket_id=?", (tid,))}
    result = {"added": [], "updated": [], "removed": [], "errors": []}

    for filename, path in disk_files.items():
        known = existing.get(filename)
        if known and not _modified_since(path, known["updated_at"]):
            continue
        analysis = estimate_print(path, settings)
        if known:
            update_print_analysis(db, known["id"], analysis, status="to_do")
            result["updated"].append(filename)
        else:
            insert_print(db, tid, path, analysis)
            result["added"].append(filename)
        if analysis.get("error"):
            result["errors"].append({"file": filename, "error": analysis["error"]})

    for filename, known in existing.items():
        if filename not in disk_files:
            db.execute("DELETE FROM prints WHERE id=?", (known["id"],))
            result["removed"].append(filename)

    db.commit()
    return jsonify({"summary": result, "ticket": ticket_with_prints(db, tid)})
