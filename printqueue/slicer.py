"""Print estimates, and the PrusaSlicer config built from a ticket's requested settings."""

import os
import re
import tempfile
from pathlib import Path

from flask import current_app

from estimators.bgcode_estimator import parse_bgcode
from estimators.stl_estimator import analyze_stl_with_prusaslicer
from estimators.three_mf_estimator import analyze_3mf_with_prusaslicer

# Ticket columns that change how a print is sliced.
TICKET_SETTING_FIELDS = ("filament", "infill_density", "infill_pattern", "layer_height", "top_and_bottom_fill_pattern")

# g/cm³, used so PrusaSlicer's filament mass matches the ticket's material.
FILAMENT_DENSITIES = {
    "PLA": 1.24,
    "PETG": 1.27,
    "ABS": 1.04,
    "ASA": 1.07,
    "TPU": 1.21,
    "PC": 1.20,
}


def ticket_slicer_settings(db, ticket_id):
    """The ticket's requested slicer settings, keyed by TICKET_SETTING_FIELDS."""
    row = db.execute(f"SELECT {', '.join(TICKET_SETTING_FIELDS)} FROM tickets WHERE id=?", (ticket_id,)).fetchone()
    return {field: (row[field] or "") for field in TICKET_SETTING_FIELDS} if row else {}


# ---------------------------------------------------------------------------
# Ticket values -> PrusaSlicer values
# ---------------------------------------------------------------------------

def normalize_prusaslicer_value(value):
    """'Gyroid (default)' -> 'gyroid'."""
    text = str(value or "").strip().replace("(default)", "").replace("Default", "")
    return re.sub(r"[^a-zA-Z0-9]+", "_", text).strip("_").lower()


def canonical_filament_type(value):
    """Map free-text filament like 'PETG (Black)' to a known type, or None."""
    for word in re.findall(r"[A-Z]+", str(value or "").upper()):
        if word in FILAMENT_DENSITIES:
            return word
    return None


def parse_leading_number(value):
    """Parse '15%', '0.2 mm', '15 (default)' or 20 into a float; None if there is no number."""
    match = re.search(r"\d+(?:\.\d+)?|\.\d+", str(value if value is not None else ""))
    return float(match.group(0)) if match else None


def slicer_overrides(ticket_settings):
    """PrusaSlicer config keys and values for a ticket's settings."""
    overrides = {}
    filament = canonical_filament_type(ticket_settings.get("filament"))
    if filament:
        # Only known types: PrusaSlicer may reject free text like "PLA (Black)".
        overrides["filament_type"] = filament
        overrides["filament_density"] = str(FILAMENT_DENSITIES[filament])
    density = parse_leading_number(ticket_settings.get("infill_density"))
    if density is not None:
        overrides["fill_density"] = str(round(density / 100 if density >= 1 else density, 3))
    if ticket_settings.get("infill_pattern"):
        overrides["fill_pattern"] = normalize_prusaslicer_value(ticket_settings["infill_pattern"])
    layer_height = parse_leading_number(ticket_settings.get("layer_height"))
    if layer_height:
        overrides["layer_height"] = str(layer_height)
    if ticket_settings.get("top_and_bottom_fill_pattern"):
        pattern = normalize_prusaslicer_value(ticket_settings["top_and_bottom_fill_pattern"])
        overrides["top_fill_pattern"] = pattern
        overrides["bottom_fill_pattern"] = pattern
    return overrides


def write_prusaslicer_custom_config(default_config_path, ticket_settings, output_path):
    """Write the default config with the ticket's settings applied. Returns the path, or None on failure."""
    try:
        content = Path(default_config_path).read_text(encoding="utf-8")
        for key, value in slicer_overrides(ticket_settings).items():
            line = re.compile(rf"(?m)^{re.escape(key)}\s*=.*$")
            if line.search(content):
                content = line.sub(f"{key} = {value}", content)
            else:
                content = content.rstrip() + f"\n{key} = {value}\n"
        output = Path(output_path)
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(content, encoding="utf-8")
        return str(output)
    except OSError as exc:
        print(f"Warning: failed to write PrusaSlicer config: {exc}")
        return None


def write_ticket_config(ticket_settings, prefix="printqueue_"):
    """A temp config with the ticket's settings, or None if it has none. The caller deletes it."""
    applied = {k: v for k, v in ticket_settings.items() if v}
    if not applied:
        return None
    fd, path = tempfile.mkstemp(prefix=prefix, suffix=".ini")
    os.close(fd)
    if write_prusaslicer_custom_config(current_app.config["SLICER_CONFIG"], applied, path):
        return path
    os.unlink(path)
    return None


# ---------------------------------------------------------------------------
# Estimates
# ---------------------------------------------------------------------------

def _run_estimator(filepath, config_path):
    slicer = current_app.config["PRUSA_SLICER_PATH"]
    ext = Path(filepath).suffix.lower()
    if ext in (".3mf", ".stp"):
        if not slicer:
            return {"error": "PrusaSlicer path not configured"}
        return analyze_3mf_with_prusaslicer(str(filepath), slicer, str(config_path))
    if ext == ".stl":
        return analyze_stl_with_prusaslicer(str(filepath), slicer, str(config_path))
    return {"error": f"Unsupported file type: {ext}"}


def _sliced_ok(result):
    return not result.get("error") and (result.get("config") or {}).get("method") == "PrusaSlicer G-code generation"


def estimate_print(filepath, ticket_settings=None):
    """Estimate time and filament for a model file, sliced with the ticket's settings when it has any."""
    if Path(filepath).suffix.lower() == ".bgcode":
        # Already sliced: the file carries its own estimates.
        return parse_bgcode(str(filepath))

    applied = {k: v for k, v in (ticket_settings or {}).items() if v}
    ticket_config = write_ticket_config(applied, prefix="printqueue_estimate_")
    if ticket_config:
        try:
            result = _run_estimator(filepath, ticket_config)
        finally:
            os.unlink(ticket_config)
        if _sliced_ok(result):
            result["config"]["ticket_settings"] = applied
            return result
        print(f"Warning: slicing {filepath} with ticket settings {applied} failed; retrying with defaults")

    result = _run_estimator(filepath, current_app.config["SLICER_CONFIG"])
    # A ticket value PrusaSlicer rejects (e.g. an unknown infill pattern)
    # shouldn't cost us the slicer estimate entirely.
    if applied and result.get("config") is not None:
        result["config"]["ticket_settings_ignored"] = applied
    return result
