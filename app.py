"""
PrintQueue — Local 3D Print Ticket Manager
Flask + SQLite backend
"""

import os
import json
import sqlite3
import shutil
import subprocess
import re
from datetime import datetime
from pathlib import Path
from flask import Flask, request, jsonify, send_from_directory, g, Response, stream_with_context
from dotenv import load_dotenv

load_dotenv()

# ---------------------------------------------------------------------------
# Config
# ---------------------------------------------------------------------------

def get_env_path(name):
    raw = os.getenv(name, "") or ""
    raw = raw.strip()
    if (raw.startswith('"') and raw.endswith('"')) or (raw.startswith("'") and raw.endswith("'")):
        raw = raw[1:-1].strip()
    raw = os.path.expanduser(os.path.expandvars(raw))
    raw = os.path.normpath(raw)
    return Path(raw)

BASE_DIR = Path(__file__).parent
# Database directory and path
DB_DIR = BASE_DIR / "db"
DB_DIR.mkdir(parents=True, exist_ok=True)
DB_PATH = DB_DIR / "printqueue.db"
STATIC_DIR = BASE_DIR / "static"
TEMPLATES_DIR = BASE_DIR / "templates"
PRINT_ROOT_DIR = get_env_path('PRINT_ROOT_DIR')
PRUSA_SLICER_PATH = str(get_env_path('PRUSA_SLICER_PATH')) if os.getenv('PRUSA_SLICER_PATH') else None

PRINT_ROOT_DIR.mkdir(parents=True, exist_ok=True)

app = Flask(__name__, static_folder=str(STATIC_DIR), template_folder=str(TEMPLATES_DIR))

# Use the migration-based initializer in db/init_db.py
from db.init_db import init_db

# ---------------------------------------------------------------------------
# Database
# ---------------------------------------------------------------------------

def get_db():
    if "db" not in g:
        g.db = sqlite3.connect(str(DB_PATH), detect_types=sqlite3.PARSE_DECLTYPES)
        g.db.row_factory = sqlite3.Row
        g.db.execute("PRAGMA journal_mode=WAL")
        g.db.execute("PRAGMA foreign_keys=ON")
    return g.db


@app.teardown_appcontext
def close_db(exc):
    db = g.pop("db", None)
    if db:
        db.close()


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def now_iso():
    return datetime.utcnow().strftime("%Y-%m-%dT%H:%M:%SZ")


def row_to_dict(row):
    return dict(row) if row else None


def normalize_ticket_status(ticket):
    if not ticket:
        return ticket
    if ticket.get("status") in ("delivered", "archived"):
        ticket["status"] = "closed"
    if ticket.get("status") == "closed" and not ticket.get("closed_at"):
        ticket["closed_at"] = ticket.get("updated_at")
    if not ticket.get("closed_at") and ticket.get("archived_at"):
        ticket["closed_at"] = ticket.get("archived_at")
    return ticket


def ticket_with_prints(db, ticket_id):
    ticket = normalize_ticket_status(row_to_dict(db.execute("SELECT * FROM tickets WHERE id=?", (ticket_id,)).fetchone()))
    if not ticket:
        return None
    prints = [row_to_dict(r) for r in db.execute(
        "SELECT * FROM prints WHERE ticket_id=? ORDER BY id", (ticket_id,)).fetchall()]
    for p in prints:
        if p.get("config_json"):
            p["config"] = json.loads(p["config_json"])
        if p.get("issues_json"):
            p["issues"] = json.loads(p["issues_json"])
        p.pop("config_json", None)
        p.pop("issues_json", None)
    
    ticket["prints"] = prints
    ticket["print_count"] = sum((p.get("quantity", 1) or 1) for p in prints)
    
    # Calculate totals accounting for quantities
    total_time = 0
    total_filament = 0
    remaining_copies = 0
    remaining_time = 0
    remaining_filament = 0
    
    for p in prints:
        qty = p.get("quantity", 1) or 1
        qty_completed = p.get("quantity_completed", 0) or 0
        time = p.get("time_minutes") or 0
        filament = p.get("filament_mass_g") or 0
        status = p.get("status", "to_do")
        
        # Total is based on all copies in this print
        total_time += time * qty
        total_filament += filament * qty
        
        # Remaining depends on status
        if status == "complete":
            # All copies are complete
            pass
        else:
            # Count remaining copies (not yet completed)
            remaining_copies += qty - qty_completed
            remaining_time += time * (qty - qty_completed)
            remaining_filament += filament * (qty - qty_completed)
    
    ticket["total_time_minutes"] = total_time
    ticket["total_filament_g"] = total_filament
    ticket["remaining_prints"] = remaining_copies
    ticket["remaining_time_minutes"] = remaining_time
    ticket["remaining_filament_g"] = remaining_filament
    return ticket


def _run_estimator(filepath_str, ext, config_path):
    """Import estimators lazily so the server starts even if numpy is missing."""
    if ext in (".3mf", ".stp"):
        from estimators.three_mf_estimator import analyze_3mf_with_prusaslicer
        return analyze_3mf_with_prusaslicer(filepath_str, PRUSA_SLICER_PATH, config_path)
    if ext == ".stl":
        from estimators.stl_estimator import analyze_stl_with_prusaslicer
        return analyze_stl_with_prusaslicer(filepath_str, PRUSA_SLICER_PATH, config_path)
    return {"error": f"Unsupported file type: {ext}"}


def _sliced_ok(result):
    return not result.get("error") and (result.get("config") or {}).get("method") == "PrusaSlicer G-code generation"


def get_ticket_slicer_settings(db, ticket_id):
    """The ticket's requested slicer settings, in the shape write_prusaslicer_custom_config takes."""
    row = db.execute(
        "SELECT filament, infill_density, infill_pattern, layer_height, top_and_bottom_fill_pattern FROM tickets WHERE id=?",
        (ticket_id,),
    ).fetchone()
    return {k: (row[k] or "") for k in row.keys()} if row else {}


def scan_and_analyze_stl(filepath_str, ticket_settings=None):
    """Estimate a model file, slicing with the ticket's settings when it has any."""
    try:
        ext = Path(filepath_str).suffix.lower()
        if ext == ".bgcode":
            # Already sliced: the file carries its own estimates.
            from estimators.bgcode_estimator import parse_bgcode
            return parse_bgcode(filepath_str)

        default_config = str(BASE_DIR / "prusa_configs" / "default.ini")
        applied = {k: v for k, v in (ticket_settings or {}).items() if v}
        if not applied:
            return _run_estimator(filepath_str, ext, default_config)

        import tempfile
        fd, ticket_config = tempfile.mkstemp(prefix="printqueue_estimate_", suffix=".ini")
        os.close(fd)
        try:
            if write_prusaslicer_custom_config(default_config, applied, ticket_config):
                result = _run_estimator(filepath_str, ext, ticket_config)
                if _sliced_ok(result):
                    result["config"]["ticket_settings"] = applied
                    return result
                print(f"Warning: slicing {filepath_str} with ticket settings {applied} failed; retrying with defaults")
        finally:
            os.unlink(ticket_config)

        # A ticket value PrusaSlicer rejects (e.g. an unknown infill pattern)
        # shouldn't cost us the slicer estimate entirely.
        result = _run_estimator(filepath_str, ext, default_config)
        if result.get("config") is not None:
            result["config"]["ticket_settings_ignored"] = applied
        return result
    except ImportError as e:
        return {"error": f"estimator unavailable: {e}"}


def build_ticket_url(ticket_id):
    """Build TeamDynamix URL for a ticket."""
    return f"https://teamdynamix.umich.edu/TDNext/Apps/46/Tickets/TicketDet.aspx?TicketID={ticket_id}"


def find_ticket_data_file(directory):
    """Locate a simple JSON metadata file beside the print files."""
    directory_path = Path(directory)
    if not directory_path.exists():
        return None

    for candidate in ("ticket.json", "metadata.json", "print.json", "request.json"):
        path = directory_path / candidate
        if path.exists() and path.is_file():
            return path

    json_files = sorted([p for p in directory_path.glob("*.json") if p.is_file()])
    return json_files[0] if json_files else None


def find_ticket_directory(ticket_id, print_root_dir=None):
    """Locate a ticket directory by ticket id in the print root or archive folder."""
    root_dir = Path(print_root_dir or PRINT_ROOT_DIR)
    if not root_dir.exists():
        return None

    search_roots = [root_dir, root_dir / "archive"]
    for base in search_roots:
        if not base.exists():
            continue
        for subdir in sorted(base.iterdir()):
            if not subdir.is_dir():
                continue
            match = re.match(r"^(\d+)\s*-\s*(.+)$", subdir.name.strip())
            if match and int(match.group(1)) == int(ticket_id):
                return subdir
    return None


def move_ticket_directory_for_ticket(ticket_id, target_status, print_root_dir=None):
    """Move a ticket directory to or from the archive folder based on ticket status."""
    root_dir = Path(print_root_dir or PRINT_ROOT_DIR)
    if not root_dir.exists():
        return None

    current_dir = find_ticket_directory(ticket_id, print_root_dir=root_dir)
    if not current_dir:
        return None

    archive_dir = root_dir / "archive"
    archive_dir.mkdir(parents=True, exist_ok=True)

    desired_parent = archive_dir if str(target_status).lower() == "closed" else root_dir
    if current_dir.parent == desired_parent:
        return current_dir

    target_dir = desired_parent / current_dir.name
    if target_dir.exists() and target_dir.resolve() != current_dir.resolve():
        suffix = 1
        while True:
            candidate = desired_parent / f"{current_dir.name} ({suffix})"
            if not candidate.exists():
                target_dir = candidate
                break
            suffix += 1

    current_dir.rename(target_dir)
    return target_dir


def get_print_quantity_from_metadata(metadata):
    """Extract a positive print quantity from ticket metadata."""
    if not isinstance(metadata, dict):
        return 1

    custom_attributes = metadata.get("custom_attributes") or metadata.get("customAttributes") or {}
    if not isinstance(custom_attributes, dict):
        custom_attributes = {}

    raw_value = None
    for key in ("number_of_prints",):
        raw_value = metadata.get(key)
        if raw_value not in (None, ""):
            break
        raw_value = custom_attributes.get(key)
        if raw_value not in (None, ""):
            break

    if raw_value in (None, ""):
        return 1

    try:
        quantity = int(raw_value)
    except (TypeError, ValueError):
        return 1

    return quantity if quantity >= 1 else 1


def load_ticket_metadata_from_json(metadata_path):
    """Load ticket metadata from a simple JSON structure."""
    if not metadata_path:
        return {}

    try:
        with open(metadata_path, "r", encoding="utf-8") as fh:
            payload = json.load(fh)
    except Exception:
        return {}

    if not isinstance(payload, dict):
        return {}

    custom_attributes = payload.get("custom_attributes") or payload.get("customAttributes") or {}
    if not isinstance(custom_attributes, dict):
        custom_attributes = {}

    def pick(*keys):
        for key in keys:
            value = payload.get(key)
            if value not in (None, ""):
                return value
        for key in keys:
            value = custom_attributes.get(key)
            if value not in (None, ""):
                return value
        return ""

    return {
        "request_id": payload.get("request_id") or payload.get("requestId"),
        "title": payload.get("title") or "",
        "requestor": payload.get("requestor") or payload.get("requestorFullName") or payload.get("requestorEmail") or "",
        "responsible": payload.get("responsible") or "",
        "description": payload.get("description") or "",
        "filament": pick("filament", "filamenttype_3d_printing"),
        "infill_density": pick("infill_density"),
        "infill_pattern": pick("infill_pattern"),
        "layer_height": pick("layer_height"),
        "top_and_bottom_fill_pattern": pick("top_and_bottom_fill_pattern"),
        "number_of_prints": get_print_quantity_from_metadata(payload),
    }


def normalize_prusaslicer_value(value):
    """Normalize user-facing values into PrusaSlicer-compatible config tokens."""
    if value is None:
        return ""

    text = str(value).strip()
    if not text:
        return ""

    text = text.replace("(default)", "").replace("Default", "")
    text = re.sub(r"[^a-zA-Z0-9]+", "_", text).strip("_").lower()
    return text


# g/cm³, used so PrusaSlicer's filament mass matches the ticket's material.
FILAMENT_DENSITIES = {
    "PLA": 1.24,
    "PETG": 1.27,
    "ABS": 1.04,
    "ASA": 1.07,
    "TPU": 1.21,
    "PC": 1.20,
}


def canonical_filament_type(value):
    """Map free-text filament like 'PETG (Black)' to a known type, or None."""
    words = re.findall(r"[A-Z]+", str(value or "").upper())
    for word in words:
        if word in FILAMENT_DENSITIES:
            return word
    return None


def parse_leading_number(value):
    """Parse '15%', '0.2 mm' or 20 into a float; None if there is no number."""
    match = re.search(r"\d+(?:\.\d+)?|\.\d+", str(value if value is not None else ""))
    return float(match.group(0)) if match else None


def write_prusaslicer_custom_config(default_config_path, ticket_settings, output_path):
    """Create a temporary PrusaSlicer config by overriding selected values in the default config."""
    default_path = Path(default_config_path)
    if not default_path.exists():
        return None

    try:
        with open(default_path, "r", encoding="utf-8") as fh:
            content = fh.read()

        settings = {}
        filament = canonical_filament_type(ticket_settings.get("filament"))
        if filament:
            # Only known types: PrusaSlicer may reject free text like "PLA (Black)".
            settings["filament_type"] = filament
            settings["filament_density"] = str(FILAMENT_DENSITIES[filament])
        density = parse_leading_number(ticket_settings.get("infill_density"))
        if density is not None:
            if density >= 1:
                density = density / 100.0
            settings["fill_density"] = str(round(density, 3))
        if ticket_settings.get("infill_pattern"):
            settings["fill_pattern"] = normalize_prusaslicer_value(ticket_settings["infill_pattern"])
        layer_height = parse_leading_number(ticket_settings.get("layer_height"))
        if layer_height:
            settings["layer_height"] = str(layer_height)
        if ticket_settings.get("top_and_bottom_fill_pattern"):
            pattern = normalize_prusaslicer_value(ticket_settings["top_and_bottom_fill_pattern"])
            settings["top_fill_pattern"] = pattern
            settings["bottom_fill_pattern"] = pattern

        for key, value in settings.items():
            pattern = re.compile(rf"(?m)^{re.escape(key)}\s*=.*$")
            if pattern.search(content):
                content = pattern.sub(f"{key} = {value}", content)
            else:
                content = content.rstrip() + f"\n{key} = {value}\n"

        output = Path(output_path)
        output.parent.mkdir(parents=True, exist_ok=True)
        with open(output, "w", encoding="utf-8") as fh:
            fh.write(content)
        return str(output)
    except Exception as exc:
        print(f"Warning: failed to write PrusaSlicer config: {exc}")
        return None


def scan_print_root_directory():
    """
    Scan PRINT_ROOT_DIR for subdirectories matching pattern: <ticket_id> - <username>
    Returns list of dicts with ticket_id, username, and model files.
    """
    import re
    results = []

    if not PRINT_ROOT_DIR.exists():
        return results
    
    for subdir in PRINT_ROOT_DIR.iterdir():
        if not subdir.is_dir():
            continue
        
        # Parse directory name: "<ticket_id> - <username>"
        # More flexible pattern to handle varying spacing
        match = re.match(r"^(\d+)\s*-\s*(.+)\s\((.+)\)$", subdir.name.strip())

        if not match:
            continue
        
        ticket_id = int(match.group(1))
        title = match.group(2).strip()
        username = match.group(3).strip()
        
        # Find all STL, STP, and 3MF files in this subdirectory
        files = sorted([f for f in subdir.glob("*") if f.is_file() and f.suffix.lower() in ('.stl', '.stp', '.3mf', '.bgcode')])
        
        if files:
            results.append({
                "ticket_id": ticket_id,
                "title": title,
                "username": username,
                "directory": str(subdir),
                "stl_files": [str(f) for f in files],
            })
    
    return results


# ---------------------------------------------------------------------------
# Routes — Tickets
# ---------------------------------------------------------------------------

@app.route("/")
def index():
    return send_from_directory(str(BASE_DIR), "index.html")


@app.route("/api/tickets", methods=["GET"])
def list_tickets():
    db = get_db()
    rows = db.execute("SELECT * FROM tickets ORDER BY priority DESC, id DESC").fetchall()
    tickets = []
    for row in rows:
        t = normalize_ticket_status(row_to_dict(row))
        prints = db.execute(
            "SELECT id, filename, status, time_minutes, filament_mass_g, quantity, quantity_completed, issues_json, created_at FROM prints WHERE ticket_id=? ORDER BY created_at DESC",
            (t["id"],)
        ).fetchall()
        t["prints"] = [
            {
                "id": p["id"],
                "filename": p["filename"],
                "status": p["status"],
                "quantity": p["quantity"],
                "quantity_completed": p["quantity_completed"],
            }
            for p in prints
        ]
        t["print_count"] = sum((p["quantity"] or 1) for p in prints)
        
        # Calculate remaining accounting for quantities
        remaining_prints = 0
        remaining_time = 0
        remaining_filament = 0
        for p in prints:
            qty = p["quantity"] or 1
            qty_completed = p["quantity_completed"] or 0
            time = p["time_minutes"] or 0
            filament = p["filament_mass_g"] or 0
            status = p["status"]
            
            if status != "complete":
                remaining_copies = qty - qty_completed
                remaining_prints += remaining_copies
                remaining_time += time * remaining_copies
                remaining_filament += filament * remaining_copies
        
        t["remaining_prints"] = remaining_prints
        t["remaining_time_minutes"] = remaining_time
        t["remaining_filament_g"] = remaining_filament
        
        issues = set()
        for p in prints:
            if p["issues_json"]:
                try:
                    parsed = json.loads(p["issues_json"])
                    if isinstance(parsed, list):
                        issues.update(str(item) for item in parsed if item)
                except json.JSONDecodeError:
                    issues.add(str(p["issues_json"]))
        t["issues"] = sorted(issues)
        tickets.append(t)
    return jsonify(tickets)


@app.route("/api/tickets", methods=["POST"])
def create_ticket():
    data = request.json or {}
    if not data.get("title"):
        return jsonify({"error": "title is required"}), 400
    ts = now_iso()
    db = get_db()
    
    # If external_ticket_id is provided, use it; otherwise use auto-increment
    external_ticket_id = data.get("external_ticket_id")
    ticket_url = build_ticket_url(external_ticket_id) if external_ticket_id else None
    
    cur = db.execute(
        "INSERT INTO tickets (title, requester, username, external_ticket_id, ticket_url, notes, status, priority, created_at, updated_at) "
        "VALUES (?,?,?,?,?,?,?,?,?,?)",
        (data["title"], data.get("requester", ""), data.get("username", ""),
         external_ticket_id, ticket_url, data.get("notes", ""),
         data.get("status", "received"), data.get("priority", 0), ts, ts)
    )
    db.commit()
    return jsonify(ticket_with_prints(db, cur.lastrowid)), 201


@app.route("/api/tickets/<int:tid>", methods=["GET"])
def get_ticket(tid):
    ticket = ticket_with_prints(get_db(), tid)
    if not ticket:
        return jsonify({"error": "not found"}), 404
    return jsonify(ticket)


@app.route("/api/tickets/<int:tid>", methods=["PATCH"])
def update_ticket(tid):
    db = get_db()
    data = request.json or {}
    allowed = {"title", "requester", "notes", "status", "priority"}
    updates = {k: v for k, v in data.items() if k in allowed}
    if not updates:
        return jsonify({"error": "nothing to update"}), 400

    current_ticket = row_to_dict(db.execute("SELECT id, external_ticket_id, status FROM tickets WHERE id=?", (tid,)).fetchone())
    if not current_ticket:
        return jsonify({"error": "not found"}), 404
    # Accept a few frontend status aliases and map them to canonical DB values
    status_aliases = {
        "awaiting_filament": "awaiting_input",
        "in_progress": "in_process",
        "todo": "queued",
        "done": "complete",
    }
    if updates.get("status") in status_aliases:
        updates["status"] = status_aliases[updates["status"]]

    if updates.get("status") in ("delivered", "archived"):
        updates["status"] = "closed"
    if updates.get("status") == "closed":
        updates["closed_at"] = now_iso()
    elif "status" in updates:
        updates["closed_at"] = None
    updates["updated_at"] = now_iso()
    set_clause = ", ".join(f"{k}=?" for k in updates)
    db.execute(f"UPDATE tickets SET {set_clause} WHERE id=?", (*updates.values(), tid))
    db.commit()

    if "status" in updates:
        target_status = updates["status"]
        try:
            move_ticket_directory_for_ticket(current_ticket.get("external_ticket_id") or tid, target_status)
        except Exception as exc:
            print(f"Warning: failed to move ticket directory for ticket {tid}: {exc}")

    ticket = ticket_with_prints(db, tid)
    if not ticket:
        return jsonify({"error": "not found"}), 404
    return jsonify(ticket)


@app.route("/api/tickets/<int:tid>", methods=["DELETE"])
def delete_ticket(tid):
    db = get_db()
    db.execute("DELETE FROM tickets WHERE id=?", (tid,))
    db.commit()
    return jsonify({"deleted": tid})


# ---------------------------------------------------------------------------
# Routes — STL directory scanning
# ---------------------------------------------------------------------------

@app.route("/api/import-from-directory", methods=["POST"])
def import_from_directory():
    """
    Scan PRINT_ROOT_DIR and create tickets for new directories only.
    Existing ticket directories are skipped so the scan does not update
    existing tickets or add prints to already-imported tickets.
    """
    scanned = scan_print_root_directory()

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

        for item in scanned:
            ticket_id = item["ticket_id"]
            ticket_title = item["title"]
            username = item["username"]
            stl_files = item["stl_files"]
            ts = now_iso()

            yield emit({"type": "ticket", "ticket_id": ticket_id})

            existing = db.execute(
                "SELECT id FROM tickets WHERE external_ticket_id=?",
                (ticket_id,)
            ).fetchone()

            if existing:
                result["skipped_tickets"] += 1
                yield emit({"type": "ticket", "ticket_id": ticket_id, "status": "skipped"})
                continue

            ticket_metadata_path = find_ticket_data_file(item["directory"])
            ticket_metadata = load_ticket_metadata_from_json(ticket_metadata_path) if ticket_metadata_path else {}

            title = ticket_metadata.get("title") or (f"TDX #{ticket_id} - {ticket_title}" if ticket_title else f"TDX #{ticket_id}")
            requester = ticket_metadata.get("requestor") or username
            responsible = ticket_metadata.get("responsible") or ""
            description = ticket_metadata.get("description") or ""
            filament = ticket_metadata.get("filament") or ""
            infill_density = ticket_metadata.get("infill_density") or ""
            infill_pattern = ticket_metadata.get("infill_pattern") or ""
            layer_height = ticket_metadata.get("layer_height") or ""
            top_and_bottom_fill_pattern = ticket_metadata.get("top_and_bottom_fill_pattern") or ""
            print_quantity = get_print_quantity_from_metadata(ticket_metadata)

            external_ticket_id = ticket_id
            try:
                external_ticket_id = int(ticket_metadata.get("request_id") or ticket_id)
            except (TypeError, ValueError):
                external_ticket_id = ticket_id
            ticket_url = build_ticket_url(external_ticket_id) if external_ticket_id else None

            db.execute(
                "INSERT INTO tickets (id, title, requester, username, external_ticket_id, ticket_url, status, created_at, updated_at, responsible, description, filament, infill_density, infill_pattern, layer_height, top_and_bottom_fill_pattern) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (ticket_id, title, requester, username, external_ticket_id, ticket_url, "received", ts, ts,
                 responsible, description, filament, infill_density, infill_pattern, layer_height, top_and_bottom_fill_pattern)
            )
            db.commit()
            ticket_row_id = ticket_id
            result["created_tickets"] += 1
            ticket_slicer_settings = get_ticket_slicer_settings(db, ticket_row_id)

            for stl_path in stl_files:
                filename = Path(stl_path).name
                result["files_processed"].append({"filename": filename, "status": "processing", "path": stl_path, "ticket_id": ticket_id})
                yield emit({"type": "file", "ticket_id": ticket_id, "filename": filename, "status": "processing"})

                analysis = scan_and_analyze_stl(stl_path, ticket_slicer_settings)
                error = analysis.get("error")

                db.execute(
                    """INSERT INTO prints
                        (ticket_id, filename, filepath, status,
                         size_x_mm, size_y_mm, size_z_mm, volume_mm3, triangle_count,
                         has_overhangs, overhang_area_mm2, support_vol_mm3,
                         layer_count, filament_length_m, filament_mass_g,
                         time_minutes, time_formatted, config_json, issues_json, parse_error,
                         quantity, quantity_completed, created_at, updated_at)
                       VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                    (
                        ticket_row_id, filename, stl_path, "to_do",
                        analysis.get("size_x_mm"), analysis.get("size_y_mm"), analysis.get("size_z_mm"),
                        analysis.get("volume_mm3"), analysis.get("triangle_count"),
                        analysis.get("has_overhangs"), analysis.get("overhang_area_mm2"), analysis.get("support_vol_mm3"),
                        analysis.get("layer_count"), analysis.get("filament_length_m"),
                        analysis.get("filament_mass_g"), analysis.get("time_minutes"),
                        analysis.get("time_formatted"),
                        json.dumps(analysis.get("config")) if analysis.get("config") else None,
                        json.dumps(analysis.get("issues")) if analysis.get("issues") else None,
                        error,
                        print_quantity, 0,
                        ts, ts,
                    ),
                )
                db.commit()
                result["added_prints"] += 1
                result["files_processed"][-1]["status"] = "completed" if not error else "error"
                yield emit({"type": "file", "ticket_id": ticket_id, "filename": filename, "status": result["files_processed"][-1]["status"]})

                if error:
                    result["errors"].append({"file": filename, "error": error})

            db.execute("UPDATE tickets SET updated_at=? WHERE id=?", (ts, ticket_row_id))
            db.commit()
            result["tickets"].append(ticket_with_prints(db, ticket_row_id))

        yield emit({"type": "summary", "summary": result})

    return Response(stream_with_context(generate()), mimetype='application/x-ndjson')


# ---------------------------------------------------------------------------
# Routes — Prints
# ---------------------------------------------------------------------------

@app.route("/api/tickets/<int:tid>/prints", methods=["POST"])
def add_print(tid):
    """
    Add a print to a ticket by filepath.
    Body: { "filepath": "/Volumes/Scratch/3D Print Test/123 - user/part.stl" }
    Supports .stl, .stp, and .3mf models.
    """
    db = get_db()
    ticket = db.execute("SELECT id FROM tickets WHERE id=?", (tid,)).fetchone()
    if not ticket:
        return jsonify({"error": "ticket not found"}), 404

    data = request.json or {}
    filepath = data.get("filepath", "").strip()
    if not filepath:
        return jsonify({"error": "filepath is required"}), 400

    filepath_obj = Path(filepath)
    if not filepath_obj.exists():
        return jsonify({"error": f"file not found: {filepath}"}), 404
    
    # Analyze model file
    result = scan_and_analyze_stl(filepath, get_ticket_slicer_settings(db, tid))
    error = result.get("error")
    ts = now_iso()
    filename = filepath_obj.name

    cur = db.execute(
        """INSERT INTO prints
            (ticket_id, filename, filepath, status,
             size_x_mm, size_y_mm, size_z_mm, volume_mm3, triangle_count,
             has_overhangs, overhang_area_mm2, support_vol_mm3,
             layer_count, filament_length_m, filament_mass_g,
             time_minutes, time_formatted, config_json, issues_json, parse_error,
             created_at, updated_at)
           VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        (
            tid, filename, filepath, "to_do",
            result.get("size_x_mm"), result.get("size_y_mm"), result.get("size_z_mm"),
            result.get("volume_mm3"), result.get("triangle_count"),
            result.get("has_overhangs"), result.get("overhang_area_mm2"), result.get("support_vol_mm3"),
            result.get("layer_count"), result.get("filament_length_m"),
            result.get("filament_mass_g"), result.get("time_minutes"),
            result.get("time_formatted"),
            json.dumps(result.get("config")) if result.get("config") else None,
            json.dumps(result.get("issues")) if result.get("issues") else None,
            error,
            ts, ts,
        ),
    )
    db.execute("UPDATE tickets SET updated_at=? WHERE id=?", (ts, tid))
    db.commit()
    return jsonify(ticket_with_prints(db, tid)), 201


@app.route("/api/prints/<int:pid>", methods=["PATCH"])
def update_print(pid):
    db = get_db()
    data = request.json or {}
    
    # Get current print
    p = row_to_dict(db.execute("SELECT * FROM prints WHERE id=?", (pid,)).fetchone())
    if not p:
        return jsonify({"error": "not found"}), 404
    
    new_status = data.get("status", p["status"])
    new_quantity = data.get("quantity")
    quantity_completed = data.get("quantity_completed")
    new_notes = data.get("notes")
    
    # Validate quantity updates
    if new_quantity is not None:
        new_quantity = int(new_quantity)
        if new_quantity < 1:
            return jsonify({"error": "quantity must be >= 1"}), 400
    
    # Validate quantity_completed updates
    if quantity_completed is not None:
        quantity_completed = int(quantity_completed)
        if quantity_completed < 0:
            return jsonify({"error": "quantity_completed must be >= 0"}), 400
        if quantity_completed > (p.get("quantity", 1) or 1):
            return jsonify({"error": "quantity_completed cannot exceed quantity"}), 400
    
    ts = now_iso()
    
    # Build updates
    updates = {}
    if new_status != p["status"]:
        updates["status"] = new_status
    if new_quantity is not None:
        updates["quantity"] = new_quantity
    if quantity_completed is not None:
        updates["quantity_completed"] = quantity_completed
    if new_notes is not None:
        updates["notes"] = new_notes
    
    if not updates:
        return jsonify({"error": "nothing to update"}), 400
    
    updates["updated_at"] = ts
    set_clause = ", ".join(f"{k}=?" for k in updates)
    db.execute(f"UPDATE prints SET {set_clause} WHERE id=?", (*updates.values(), pid))
    
    db.commit()
    
    # Return updated ticket with all prints
    p_updated = row_to_dict(db.execute("SELECT * FROM prints WHERE id=?", (pid,)).fetchone())
    if p_updated:
        ticket_id = p_updated["ticket_id"]
        return jsonify(ticket_with_prints(db, ticket_id))
    return jsonify({"error": "not found"}), 404


@app.route("/api/prints/<int:pid>/increment-completed", methods=["POST"])
def increment_completed(pid):
    db = get_db()
    
    # Get current print
    p = row_to_dict(db.execute("SELECT * FROM prints WHERE id=?", (pid,)).fetchone())
    if not p:
        return jsonify({"error": "not found"}), 404
    
    qty = p.get("quantity", 1) or 1
    qty_completed = p.get("quantity_completed", 0) or 0
    
    if qty_completed >= qty:
        return jsonify({"error": "already completed all copies"}), 400
    
    qty_completed += 1
    
    ts = now_iso()
    db.execute("UPDATE prints SET quantity_completed=?, updated_at=? WHERE id=?", (qty_completed, ts, pid))
    db.commit()
    
    ticket_id = p["ticket_id"]
    return jsonify(ticket_with_prints(db, ticket_id))


@app.route("/api/prints/<int:pid>/decrement-completed", methods=["POST"])
def decrement_completed(pid):
    db = get_db()
    
    # Get current print
    p = row_to_dict(db.execute("SELECT * FROM prints WHERE id=?", (pid,)).fetchone())
    if not p:
        return jsonify({"error": "not found"}), 404
    
    qty_completed = p.get("quantity_completed", 0) or 0
    
    if qty_completed <= 0:
        return jsonify({"error": "no completed copies to decrement"}), 400
    
    qty_completed -= 1
    
    ts = now_iso()
    db.execute("UPDATE prints SET quantity_completed=?, updated_at=? WHERE id=?", (qty_completed, ts, pid))
    db.commit()
    
    ticket_id = p["ticket_id"]
    return jsonify(ticket_with_prints(db, ticket_id))


@app.route("/api/prints/<int:pid>", methods=["DELETE"])
def delete_print(pid):
    db = get_db()
    p = db.execute("SELECT ticket_id FROM prints WHERE id=?", (pid,)).fetchone()
    if not p:
        return jsonify({"error": "not found"}), 404
    tid = p["ticket_id"]
    db.execute("DELETE FROM prints WHERE id=?", (pid,))
    db.execute("UPDATE tickets SET updated_at=? WHERE id=?", (now_iso(), tid))
    db.commit()
    return jsonify(ticket_with_prints(db, tid))


@app.route("/api/prints/<int:pid>/reanalyze", methods=["POST"])
def reanalyze_print(pid):
    """Re-run STL analysis (e.g. after file was replaced)."""
    db = get_db()
    p = row_to_dict(db.execute("SELECT * FROM prints WHERE id=?", (pid,)).fetchone())
    if not p:
        return jsonify({"error": "not found"}), 404

    result = scan_and_analyze_stl(p["filepath"], get_ticket_slicer_settings(db, p["ticket_id"]))
    error = result.get("error")
    ts = now_iso()
    db.execute("""UPDATE prints SET
        size_x_mm=?, size_y_mm=?, size_z_mm=?, volume_mm3=?, triangle_count=?,
        layer_count=?, filament_length_m=?, filament_mass_g=?,
        time_minutes=?, time_formatted=?, config_json=?, issues_json=?, parse_error=?, updated_at=?
        WHERE id=?""",
        (
            result.get("size_x_mm"), result.get("size_y_mm"), result.get("size_z_mm"),
            result.get("volume_mm3"), result.get("triangle_count"),
            result.get("layer_count"), result.get("filament_length_m"),
            result.get("filament_mass_g"), result.get("time_minutes"),
            result.get("time_formatted"),
            json.dumps(result.get("config")) if result.get("config") else None,
            json.dumps(result.get("issues")) if result.get("issues") else None,
            error, ts, pid,
        ),
    )
    db.commit()
    return jsonify(ticket_with_prints(db, p["ticket_id"]))


@app.route("/api/prints/<int:pid>/open-in-prusaslicer", methods=["POST"])
def open_in_prusaslicer(pid):
    """Open the print file in PrusaSlicer using the ticket's custom settings when available."""
    db = get_db()
    p = row_to_dict(db.execute(
        "SELECT p.filepath, p.ticket_id, t.filament, t.infill_density, t.infill_pattern, t.layer_height, t.top_and_bottom_fill_pattern FROM prints p JOIN tickets t ON p.ticket_id = t.id WHERE p.id=?",
        (pid,)
    ).fetchone())
    if not p:
        return jsonify({"error": "not found"}), 404
    
    filepath = p["filepath"]
    if not os.path.exists(filepath):
        return jsonify({"error": f"file not found: {filepath}"}), 404
    
    if not PRUSA_SLICER_PATH:
        return jsonify({"error": "PrusaSlicer path not configured"}), 500
    
    try:
        default_config_path = str(BASE_DIR / "prusa_configs" / "default.ini")
        config_path = default_config_path if os.path.exists(default_config_path) else None

        ticket_settings = {
            "filament": p.get("filament") or "",
            "infill_density": p.get("infill_density") or "",
            "infill_pattern": p.get("infill_pattern") or "",
            "layer_height": p.get("layer_height") or "",
            "top_and_bottom_fill_pattern": p.get("top_and_bottom_fill_pattern") or "",
        }

        if config_path and any(ticket_settings.values()):
            import tempfile
            fd, temp_config_path = tempfile.mkstemp(prefix=f"printqueue_{p.get('ticket_id')}_", suffix=".ini", dir=tempfile.gettempdir())
            os.close(fd)
            custom_config_path = write_prusaslicer_custom_config(config_path, ticket_settings, temp_config_path)
            if custom_config_path:
                config_path = custom_config_path

        if config_path and os.path.exists(config_path):
            subprocess.Popen([PRUSA_SLICER_PATH, '--load', config_path, filepath])
        else:
            subprocess.Popen([PRUSA_SLICER_PATH, filepath])
        return jsonify({"message": "Opened in PrusaSlicer"})
    except Exception as e:
        return jsonify({"error": f"Failed to open PrusaSlicer: {str(e)}"}), 500


# ---------------------------------------------------------------------------
# Stats endpoint
# ---------------------------------------------------------------------------

@app.route("/api/tickets/<int:tid>/scan-for-updates", methods=["POST"])
def scan_ticket_for_updates(tid):
    """
    Scan the ticket's directory for new/updated/deleted print files.
    - New files: add as prints in "to_do" status
    - Updated files (mtime changed): rescan and move to "to_do"
    - Missing files: delete the prints
    """
    db = get_db()
    ticket = row_to_dict(db.execute("SELECT external_ticket_id FROM tickets WHERE id=?", (tid,)).fetchone())
    if not ticket:
        return jsonify({"error": "ticket not found"}), 404
    
    external_id = ticket.get("external_ticket_id")
    if not external_id:
        return jsonify({"error": "ticket has no external ID"}), 400
    
    # Find ticket directory
    import re
    ticket_dir = None
    for subdir in Path(PRINT_ROOT_DIR).iterdir():
        if not subdir.is_dir():
            continue
        match = re.match(r"^(\d+)\s*-\s*(.+)$", subdir.name.strip())
        if match and int(match.group(1)) == external_id:
            ticket_dir = subdir
            break
    
    if not ticket_dir:
        return jsonify({"error": "ticket directory not found"}), 404

    ticket_slicer_settings = get_ticket_slicer_settings(db, tid)
    
    # List files in directory
    stl_files = sorted([f for f in ticket_dir.glob("*") if f.is_file() and f.suffix.lower() in ('.stl', '.stp', '.3mf', '.bgcode')])
    disk_files = {f.name: f for f in stl_files}
    
    # Get existing prints
    existing_prints = db.execute(
        "SELECT id, filename, filepath, status, updated_at FROM prints WHERE ticket_id=?", (tid,)
    ).fetchall()
    existing_by_name = {dict(p)["filename"]: dict(p) for p in existing_prints}
    
    ts = now_iso()
    result = {"added": [], "updated": [], "removed": [], "errors": []}
    
    # Check for new or updated files
    for filename, filepath in disk_files.items():
        if filename in existing_by_name:
            # File exists in DB - check if it's been modified
            existing = existing_by_name[filename]
            db_mtime = existing.get("updated_at")
            
            # Check file mtime
            file_stat = filepath.stat()
            file_mtime = file_stat.st_mtime
            db_mtime_ts = datetime.fromisoformat(db_mtime.replace('Z', '+00:00')).timestamp() if db_mtime else 0
            
            if file_mtime > db_mtime_ts:
                # File has been updated - rescan it
                analysis = scan_and_analyze_stl(str(filepath), ticket_slicer_settings)
                error = analysis.get("error")
                
                db.execute("""UPDATE prints SET
                    size_x_mm=?, size_y_mm=?, size_z_mm=?, volume_mm3=?, triangle_count=?,
                    layer_count=?, filament_length_m=?, filament_mass_g=?,
                    time_minutes=?, time_formatted=?, config_json=?, issues_json=?, parse_error=?, 
                    status=?, updated_at=?
                    WHERE id=?""",
                    (
                        analysis.get("size_x_mm"), analysis.get("size_y_mm"), analysis.get("size_z_mm"),
                        analysis.get("volume_mm3"), analysis.get("triangle_count"),
                        analysis.get("layer_count"), analysis.get("filament_length_m"),
                        analysis.get("filament_mass_g"), analysis.get("time_minutes"),
                        analysis.get("time_formatted"),
                        json.dumps(analysis.get("config")) if analysis.get("config") else None,
                        json.dumps(analysis.get("issues")) if analysis.get("issues") else None,
                        error, "to_do", ts, existing["id"],
                    ),
                )
                result["updated"].append(filename)
                if error:
                    result["errors"].append({"file": filename, "error": error})
        else:
            # New file - add as print
            analysis = scan_and_analyze_stl(str(filepath), ticket_slicer_settings)
            error = analysis.get("error")
            
            db.execute(
                """INSERT INTO prints
                    (ticket_id, filename, filepath, status,
                     size_x_mm, size_y_mm, size_z_mm, volume_mm3, triangle_count,
                     has_overhangs, overhang_area_mm2, support_vol_mm3,
                     layer_count, filament_length_m, filament_mass_g,
                     time_minutes, time_formatted, config_json, issues_json, parse_error,
                     created_at, updated_at)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (
                    tid, filename, str(filepath), "to_do",
                    analysis.get("size_x_mm"), analysis.get("size_y_mm"), analysis.get("size_z_mm"),
                    analysis.get("volume_mm3"), analysis.get("triangle_count"),
                    analysis.get("has_overhangs"), analysis.get("overhang_area_mm2"), analysis.get("support_vol_mm3"),
                    analysis.get("layer_count"), analysis.get("filament_length_m"),
                    analysis.get("filament_mass_g"), analysis.get("time_minutes"),
                    analysis.get("time_formatted"),
                    json.dumps(analysis.get("config")) if analysis.get("config") else None,
                    json.dumps(analysis.get("issues")) if analysis.get("issues") else None,
                    error,
                    ts, ts,
                ),
            )
            result["added"].append(filename)
            if error:
                result["errors"].append({"file": filename, "error": error})
    
    # Check for deleted files
    for filename, print_data in existing_by_name.items():
        if filename not in disk_files:
            db.execute("DELETE FROM prints WHERE id=?", (print_data["id"],))
            result["removed"].append(filename)
    
    db.commit()
    return jsonify({
        "summary": result,
        "ticket": ticket_with_prints(db, tid)
    })


@app.route("/api/stats", methods=["GET"])
def stats():
    db = get_db()
    tickets = {r[0]: r[1] for r in db.execute(
        "SELECT status, COUNT(*) FROM tickets GROUP BY status").fetchall()}
    
    # For print stats, count by status considering quantities
    print_rows = db.execute(
        "SELECT status, SUM(COALESCE(quantity, 1)) FROM prints GROUP BY status"
    ).fetchall()
    prints = {r[0]: r[1] for r in print_rows}
    
    # For totals, calculate time and filament accounting for quantities
    totals = db.execute(
        "SELECT SUM(COALESCE(time_minutes, 0) * COALESCE(quantity, 1)), "
        "       SUM(COALESCE(filament_mass_g, 0) * COALESCE(quantity, 1)) "
        "FROM prints"
    ).fetchone()
    
    return jsonify({
        "tickets": tickets,
        "prints": prints,
        "total_time_minutes": totals[0] or 0,
        "total_filament_g": totals[1] or 0,
    })


# ---------------------------------------------------------------------------
# Run
# ---------------------------------------------------------------------------

if __name__ == "__main__":
    init_db(DB_PATH, BASE_DIR)
    print("\n🖨️  PrintQueue running at http://localhost:5000")
    app.run(debug=True, port=5000)