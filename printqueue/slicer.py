"""Print estimates, and the PrusaSlicer config built from a ticket's requested settings."""

import functools
import os
import re
import subprocess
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


def read_config(path):
    """A PrusaSlicer .ini as {key: raw value}."""
    config = {}
    for line in Path(path).read_text(encoding="utf-8").splitlines():
        key, sep, value = line.partition("=")
        if sep and not line.startswith("#"):
            config[key.strip()] = value.strip()
    return config


def write_prusaslicer_custom_config(default_config_path, overrides, output_path):
    """Write the default config with `overrides` applied. Returns the path, or None on failure."""
    try:
        content = Path(default_config_path).read_text(encoding="utf-8")
        for key, value in overrides.items():
            line = re.compile(rf"(?m)^{re.escape(key)}\s*=.*$")
            new_line = f"{key} = {value}"
            if line.search(content):
                # A function, so backslashes in values (G-code's \n) aren't read as escapes.
                content = line.sub(lambda _: new_line, content)
            else:
                content = content.rstrip() + f"\n{new_line}\n"
        output = Path(output_path)
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(content, encoding="utf-8")
        return str(output)
    except OSError as exc:
        print(f"Warning: failed to write PrusaSlicer config: {exc}")
        return None


# ---------------------------------------------------------------------------
# "Generic <filament>" profiles
# ---------------------------------------------------------------------------

# Where PrusaSlicer's Generic profile isn't named after the filament type.
GENERIC_PROFILE_MATERIAL = {"TPU": "FLEX"}


@functools.lru_cache(maxsize=None)
def _resolve_profiles(slicer, printer, print_profile, material):
    """PrusaSlicer's full config for a set of system profiles, or None if it fails."""
    fd, path = tempfile.mkstemp(prefix="printqueue_profile_", suffix=".ini")
    os.close(fd)
    try:
        result = subprocess.run(
            [str(slicer), "--printer-profile", printer, "--print-profile", print_profile,
             "--material-profile", material, "--save", path],
            capture_output=True, text=True, timeout=60,
        )
        return read_config(path) if result.returncode == 0 else None
    except (OSError, subprocess.TimeoutExpired):
        return None
    finally:
        os.unlink(path)


def _profile_name(config, key):
    return config.get(key, "").strip('"')


def generic_filament_overrides(filament):
    """
    Config values that switch the default config to PrusaSlicer's "Generic <filament>"
    profile for the same printer, e.g. "Generic PETG @COREONE HF0.4".

    Returns (profile name, overrides), or (None, reason) when the profile isn't available.
    The overrides are the keys where the Generic profile differs from the default config's
    own filament profile, so customizations elsewhere in the default config are kept.
    """
    slicer = current_app.config["PRUSA_SLICER_PATH"]
    if not slicer:
        return None, "PrusaSlicer path not configured"

    base = read_config(current_app.config["SLICER_CONFIG"])
    current = _profile_name(base, "filament_settings_id")  # "Generic PLA @COREONE HF0.4"
    printer_suffix = current.partition("@")[2]               # "COREONE HF0.4"
    material = GENERIC_PROFILE_MATERIAL.get(filament, filament)
    candidates = [f"Generic {material} @{printer_suffix}"]
    if " " in printer_suffix:  # Some Generic profiles only exist without the nozzle variant.
        candidates.append(f"Generic {material} @{printer_suffix.split()[0]}")

    if current in candidates:
        return current, {}

    profiles = (_profile_name(base, "printer_settings_id"), _profile_name(base, "print_settings_id"))
    stock = _resolve_profiles(slicer, *profiles, current)
    for name in candidates:
        resolved = _resolve_profiles(slicer, *profiles, name)
        # PrusaSlicer swaps in another filament, without an error, for a profile that
        # isn't enabled, so check that we got the one we asked for.
        if stock and resolved and _profile_name(resolved, "filament_settings_id") == name:
            return name, {k: v for k, v in resolved.items() if stock.get(k) != v}

    return None, (f'No "{candidates[0]}" profile is enabled in PrusaSlicer '
                  "(add it in the Configuration Wizard's filament list)")


def ticket_config_overrides(ticket_settings):
    """
    Everything to change in the default config for a ticket: its print settings, and
    its filament's Generic profile. Returns (overrides, notes for the user).

    Without a Generic profile, only the filament's type and density are changed, so
    estimates still weigh the right material but temperatures stay the default's.
    """
    overrides = slicer_overrides(ticket_settings)
    notes = {}
    filament = overrides.get("filament_type")
    if filament:
        profile, result = generic_filament_overrides(filament)
        if profile:
            overrides.pop("filament_type")
            overrides.pop("filament_density")
            overrides.update(result)
            notes["filament_profile"] = profile
        else:
            notes["filament_profile_missing"] = result
    return overrides, notes


def write_ticket_config(ticket_settings, prefix="printqueue_"):
    """
    A temp config with the ticket's settings, or None if it has none. The caller deletes it.
    Returns (path, notes) as for ticket_config_overrides.
    """
    applied = {k: v for k, v in ticket_settings.items() if v}
    if not applied:
        return None, {}
    overrides, notes = ticket_config_overrides(applied)
    fd, path = tempfile.mkstemp(prefix=prefix, suffix=".ini")
    os.close(fd)
    if write_prusaslicer_custom_config(current_app.config["SLICER_CONFIG"], overrides, path):
        return path, notes
    os.unlink(path)
    return None, notes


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
    ticket_config, notes = write_ticket_config(applied, prefix="printqueue_estimate_")
    if ticket_config:
        try:
            result = _run_estimator(filepath, ticket_config)
        finally:
            os.unlink(ticket_config)
        if _sliced_ok(result):
            result["config"]["ticket_settings"] = applied
            result["config"].update(notes)
            return result
        print(f"Warning: slicing {filepath} with ticket settings {applied} failed; retrying with defaults")

    result = _run_estimator(filepath, current_app.config["SLICER_CONFIG"])
    # A ticket value PrusaSlicer rejects (e.g. an unknown infill pattern)
    # shouldn't cost us the slicer estimate entirely.
    if applied and result.get("config") is not None:
        result["config"]["ticket_settings_ignored"] = applied
    return result
