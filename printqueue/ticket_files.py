"""Ticket folders on disk and the ticket-data.json written beside the print files.

Folder layout under PRINT_ROOT_DIR:

    <ticket id> - <title> (<username>)/    one folder per ticket
        ticket-data.json                    exported ticket metadata
        part.stl, plate.3mf, ...            models to print (top level only)
    archive/                                closed tickets' folders
"""

import json
import re
from pathlib import Path

MODEL_EXTENSIONS = (".stl", ".stp", ".3mf", ".bgcode")

# "11685939 - Custom TV Enclosure (lecarlos)" -> id, title, username
TICKET_DIR_PATTERN = re.compile(r"^(\d+)\s*-\s*(.+)\s\((.+)\)$")


def build_ticket_url(ticket_id):
    """The TeamDynamix page for a ticket."""
    return f"https://teamdynamix.umich.edu/TDNext/Apps/46/Tickets/TicketDet.aspx?TicketID={ticket_id}"


def ticket_id_from_dirname(name):
    match = re.match(r"^(\d+)\s*-", name.strip())
    return int(match.group(1)) if match else None


def list_model_files(directory):
    """Printable model files directly inside `directory`, sorted by name.

    Subfolders are skipped on purpose: they hold source parts (e.g. PARTS/*.stp)
    that the plate files at the top level already contain.
    """
    return sorted(f for f in Path(directory).iterdir() if f.is_file() and f.suffix.lower() in MODEL_EXTENSIONS)


def scan_print_root(root):
    """Ticket folders directly under `root` that hold at least one model file."""
    if not root or not Path(root).exists():
        return []

    found = []
    for subdir in sorted(Path(root).iterdir()):
        match = TICKET_DIR_PATTERN.match(subdir.name.strip()) if subdir.is_dir() else None
        if not match:
            continue
        files = list_model_files(subdir)
        if files:
            found.append({
                "ticket_id": int(match.group(1)),
                "title": match.group(2).strip(),
                "username": match.group(3).strip(),
                "directory": subdir,
                "files": files,
            })
    return found


def find_ticket_directory(root, ticket_id):
    """A ticket's folder, whether it's open (in `root`) or closed (in `root`/archive)."""
    if not root:
        return None
    for base in (Path(root), Path(root) / "archive"):
        if not base.exists():
            continue
        for subdir in sorted(base.iterdir()):
            if subdir.is_dir() and ticket_id_from_dirname(subdir.name) == int(ticket_id):
                return subdir
    return None


def move_ticket_directory(root, ticket_id, status):
    """Move a ticket's folder into archive/ when it's closed, and back out otherwise."""
    current_dir = find_ticket_directory(root, ticket_id)
    if not current_dir:
        return None

    root = Path(root)
    target_parent = root / "archive" if str(status).lower() == "closed" else root
    if current_dir.parent == target_parent:
        return current_dir
    target_parent.mkdir(parents=True, exist_ok=True)

    target_dir = target_parent / current_dir.name
    suffix = 1
    while target_dir.exists():
        target_dir = target_parent / f"{current_dir.name} ({suffix})"
        suffix += 1

    current_dir.rename(target_dir)
    return target_dir


# ---------------------------------------------------------------------------
# ticket-data.json
# ---------------------------------------------------------------------------

def find_ticket_data_file(directory):
    """The ticket's metadata JSON in `directory`, if there is one."""
    directory = Path(directory)
    for name in ("ticket-data.json", "ticket.json", "metadata.json", "print.json", "request.json"):
        if (directory / name).is_file():
            return directory / name
    json_files = sorted(p for p in directory.glob("*.json") if p.is_file())
    return json_files[0] if json_files else None


def get_print_quantity_from_metadata(metadata):
    """Copies of each print the ticket asks for; 1 when missing or invalid."""
    if not isinstance(metadata, dict):
        return 1
    custom = metadata.get("custom_attributes") or metadata.get("customAttributes") or {}
    raw = metadata.get("number_of_prints")
    if raw in (None, "") and isinstance(custom, dict):
        raw = custom.get("number_of_prints")
    try:
        return max(1, int(raw))
    except (TypeError, ValueError):
        return 1


def load_ticket_metadata(path):
    """Read ticket-data.json into the fields a ticket stores. {} if unreadable.

    Fields are looked up at the top level, then in custom_attributes. Each
    field lists the key the export uses first, then older or alternate names.
    """
    if not path:
        return {}
    try:
        payload = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if not isinstance(payload, dict):
        return {}

    custom = payload.get("custom_attributes") or payload.get("customAttributes") or {}
    if not isinstance(custom, dict):
        custom = {}

    def pick(*keys):
        for source in (payload, custom):
            for key in keys:
                if source.get(key) not in (None, ""):
                    return source[key]
        return ""

    return {
        "request_id": pick("request_id", "requestId"),
        "title": pick("title"),
        "requested_at": pick("created_date", "created_at", "CreatedDate"),
        "requester": pick("requestor_full_name", "requestor", "requestorFullName", "requestor_email", "requestorEmail"),
        "username": pick("requestor_username", "requestorUsername"),
        "responsible": pick("responsible"),
        "description": pick("description"),
        "filament": pick("filament_type_3d_printing", "filamenttype_3d_printing", "filament"),
        "infill_density": pick("infill_density"),
        "infill_pattern": pick("infill_pattern"),
        "layer_height": pick("layer_height"),
        "top_and_bottom_fill_pattern": pick("top_and_bottom_fill_pattern"),
        "number_of_prints": get_print_quantity_from_metadata(payload),
    }
