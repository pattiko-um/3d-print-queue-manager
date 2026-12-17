"""Print routes: one model file on a ticket, and how many copies of it are done."""

import os
import subprocess
from pathlib import Path

from flask import Blueprint, current_app, jsonify, request

from printqueue.database import get_db, insert_print, now_iso, row_to_dict, ticket_with_prints, touch_ticket, update_print_analysis
from printqueue.slicer import estimate_print, ticket_slicer_settings, write_ticket_config

bp = Blueprint("prints", __name__, url_prefix="/api")

PRINT_STATUSES = ("to_do", "queued", "printing", "complete")


def get_print(db, pid):
    return row_to_dict(db.execute("SELECT * FROM prints WHERE id=?", (pid,)).fetchone())


@bp.post("/tickets/<int:tid>/prints")
def add_print(tid):
    """
    Add a model file to a ticket by path.
    Body: { "filepath": "/Volumes/Scratch/3D Print Test/123 - user/part.stl" }
    """
    db = get_db()
    if not db.execute("SELECT 1 FROM tickets WHERE id=?", (tid,)).fetchone():
        return jsonify({"error": "ticket not found"}), 404

    filepath = (request.json or {}).get("filepath", "").strip()
    if not filepath:
        return jsonify({"error": "filepath is required"}), 400
    if not Path(filepath).exists():
        return jsonify({"error": f"file not found: {filepath}"}), 404

    insert_print(db, tid, filepath, estimate_print(filepath, ticket_slicer_settings(db, tid)))
    touch_ticket(db, tid)
    db.commit()
    return jsonify(ticket_with_prints(db, tid)), 201


@bp.patch("/prints/<int:pid>")
def update_print(pid):
    db = get_db()
    p = get_print(db, pid)
    if not p:
        return jsonify({"error": "not found"}), 404

    data = request.json or {}
    updates = {}
    if data.get("status", p["status"]) != p["status"]:
        if data["status"] not in PRINT_STATUSES:
            return jsonify({"error": f"status must be one of {', '.join(PRINT_STATUSES)}"}), 400
        updates["status"] = data["status"]
    if data.get("notes") is not None:
        updates["notes"] = data["notes"]
    if data.get("quantity") is not None:
        updates["quantity"] = int(data["quantity"])
        if updates["quantity"] < 1:
            return jsonify({"error": "quantity must be >= 1"}), 400
    if data.get("quantity_completed") is not None:
        updates["quantity_completed"] = int(data["quantity_completed"])
        if updates["quantity_completed"] < 0:
            return jsonify({"error": "quantity_completed must be >= 0"}), 400
        if updates["quantity_completed"] > (p["quantity"] or 1):
            return jsonify({"error": "quantity_completed cannot exceed quantity"}), 400
    if not updates:
        return jsonify({"error": "nothing to update"}), 400

    updates["updated_at"] = now_iso()
    set_clause = ", ".join(f"{k}=?" for k in updates)
    db.execute(f"UPDATE prints SET {set_clause} WHERE id=?", (*updates.values(), pid))
    db.commit()
    return jsonify(ticket_with_prints(db, p["ticket_id"]))


def _change_completed(pid, step):
    db = get_db()
    p = get_print(db, pid)
    if not p:
        return jsonify({"error": "not found"}), 404

    completed = (p["quantity_completed"] or 0) + step
    if completed > (p["quantity"] or 1):
        return jsonify({"error": "already completed all copies"}), 400
    if completed < 0:
        return jsonify({"error": "no completed copies to decrement"}), 400

    db.execute("UPDATE prints SET quantity_completed=?, updated_at=? WHERE id=?", (completed, now_iso(), pid))
    db.commit()
    return jsonify(ticket_with_prints(db, p["ticket_id"]))


@bp.post("/prints/<int:pid>/increment-completed")
def increment_completed(pid):
    return _change_completed(pid, +1)


@bp.post("/prints/<int:pid>/decrement-completed")
def decrement_completed(pid):
    return _change_completed(pid, -1)


@bp.delete("/prints/<int:pid>")
def delete_print(pid):
    db = get_db()
    p = get_print(db, pid)
    if not p:
        return jsonify({"error": "not found"}), 404
    db.execute("DELETE FROM prints WHERE id=?", (pid,))
    touch_ticket(db, p["ticket_id"])
    db.commit()
    return jsonify(ticket_with_prints(db, p["ticket_id"]))


@bp.post("/prints/<int:pid>/reanalyze")
def reanalyze_print(pid):
    """Re-estimate a print, e.g. after its file was replaced."""
    db = get_db()
    p = get_print(db, pid)
    if not p:
        return jsonify({"error": "not found"}), 404
    update_print_analysis(db, pid, estimate_print(p["filepath"], ticket_slicer_settings(db, p["ticket_id"])))
    db.commit()
    return jsonify(ticket_with_prints(db, p["ticket_id"]))


@bp.post("/prints/<int:pid>/open-in-prusaslicer")
def open_in_prusaslicer(pid):
    """Open the print's file in PrusaSlicer with the ticket's settings applied."""
    db = get_db()
    p = get_print(db, pid)
    if not p:
        return jsonify({"error": "not found"}), 404
    if not os.path.exists(p["filepath"]):
        return jsonify({"error": f"file not found: {p['filepath']}"}), 404

    slicer = current_app.config["PRUSA_SLICER_PATH"]
    if not slicer:
        return jsonify({"error": "PrusaSlicer path not configured"}), 500

    # Left on disk: PrusaSlicer reads it after this request returns.
    config_path, notes = write_ticket_config(ticket_slicer_settings(db, p["ticket_id"]), prefix=f"printqueue_{p['ticket_id']}_")
    config_path = config_path or current_app.config["SLICER_CONFIG"]
    try:
        subprocess.Popen([str(slicer), "--load", str(config_path), p["filepath"]])
    except OSError as exc:
        return jsonify({"error": f"Failed to open PrusaSlicer: {exc}"}), 500

    response = {"message": "Opened in PrusaSlicer", "config_path": str(config_path)}
    if notes.get("filament_profile"):
        response["message"] += f" with {notes['filament_profile']}"
    if notes.get("filament_profile_missing"):
        response["warning"] = notes["filament_profile_missing"]
    return jsonify(response)
