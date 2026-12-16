"""Turning ticket settings into PrusaSlicer config, and estimating real models."""

import subprocess
from unittest import mock

import pytest

from conftest import ticket_json
from estimators.three_mf_estimator import _parse_model_info
from printqueue import BASE_DIR
from printqueue.slicer import (
    canonical_filament_type, estimate_print, normalize_prusaslicer_value,
    parse_leading_number, slicer_overrides, write_prusaslicer_custom_config,
)

DEFAULT_CONFIG = BASE_DIR / "prusa_configs" / "default.ini"


def test_parse_leading_number():
    assert parse_leading_number("15%") == 15.0
    assert parse_leading_number("15 (default)") == 15.0
    assert parse_leading_number("0.2 mm") == 0.2
    assert parse_leading_number(".28mm") == 0.28
    assert parse_leading_number(0.35) == 0.35
    assert parse_leading_number("") is None
    assert parse_leading_number(None) is None
    assert parse_leading_number("Default") is None


def test_canonical_filament_type():
    assert canonical_filament_type("PETG (Black)") == "PETG"
    assert canonical_filament_type("pla") == "PLA"
    assert canonical_filament_type("ASA - white") == "ASA"
    assert canonical_filament_type("Silk rainbow") is None
    assert canonical_filament_type("") is None


def test_normalize_prusaslicer_value():
    assert normalize_prusaslicer_value("Monotonic (default)") == "monotonic"
    assert normalize_prusaslicer_value("Gyroid (default)") == "gyroid"
    assert normalize_prusaslicer_value("Rectilinear") == "rectilinear"


def test_overrides_from_a_real_ticket(stl_ticket):
    custom = ticket_json(stl_ticket)["custom_attributes"]
    overrides = slicer_overrides({
        "filament": custom["filament_type_3d_printing"],
        "infill_density": custom["infill_density"],
        "infill_pattern": custom["infill_pattern"],
        "layer_height": custom["layer_height"],
        "top_and_bottom_fill_pattern": custom["top_and_bottom_fill_pattern"],
    })
    assert overrides == {
        "filament_type": "PLA",
        "filament_density": "1.24",
        "fill_density": str(parse_leading_number(custom["infill_density"]) / 100),
        "fill_pattern": "gyroid",
        "layer_height": str(custom["layer_height"]),
        "top_fill_pattern": "monotonic",
        "bottom_fill_pattern": "monotonic",
    }


def test_overrides_ignore_unknown_filament():
    assert slicer_overrides({"filament": "Silk rainbow"}) == {}


def test_custom_config_replaces_default_values(tmp_path):
    out = write_prusaslicer_custom_config(DEFAULT_CONFIG, {"infill_density": "20%", "filament": "PETG"}, tmp_path / "c.ini")
    content = (tmp_path / "c.ini").read_text()
    assert out == str(tmp_path / "c.ini")
    assert "fill_density = 0.2\n" in content
    assert "filament_type = PETG\n" in content
    assert "filament_density = 1.27\n" in content
    assert content.count("\nfill_density =") == 1


def test_custom_config_missing_default(tmp_path):
    assert write_prusaslicer_custom_config(tmp_path / "missing.ini", {}, tmp_path / "c.ini") is None


# ---------------------------------------------------------------------------
# Estimating the real models
# ---------------------------------------------------------------------------

def test_stl_without_slicer_falls_back_and_says_so(make_app, stl_ticket):
    with make_app().app_context():
        result = estimate_print(min(stl_ticket.glob("*.stl"), key=lambda p: p.stat().st_size))
    assert result["config"]["method"] == "geometry heuristic (fallback)"
    assert result["config"]["fallback_reason"] == "PrusaSlicer path not configured"
    assert result["time_minutes"] > 0


def test_3mf_without_slicer_is_an_error(make_app, plate_ticket):
    with make_app().app_context():
        result = estimate_print(next(plate_ticket.glob("*.3mf")))
    assert result == {"error": "PrusaSlicer path not configured"}


@pytest.mark.slicer
def test_stl_sliced_with_ticket_settings(make_app, stl_ticket):
    stl = min(stl_ticket.glob("*.stl"), key=lambda p: p.stat().st_size)
    with make_app(slicer=True).app_context():
        default = estimate_print(stl)
        coarse = estimate_print(stl, {"layer_height": "0.35", "infill_density": "15 (default)"})
        fine = estimate_print(stl, {"layer_height": "0.1"})

    assert default["config"]["method"] == coarse["config"]["method"] == "PrusaSlicer G-code generation"
    assert coarse["config"]["ticket_settings"]["layer_height"] == "0.35"
    assert fine["layer_count"] > default["layer_count"] > coarse["layer_count"]
    assert fine["time_minutes"] > coarse["time_minutes"]


@pytest.mark.slicer
def test_multi_object_3mf_plate(make_app, plate_ticket):
    with make_app(slicer=True).app_context():
        result = estimate_print(next(plate_ticket.glob("*.3mf")))

    assert not result.get("error")
    assert result["config"]["method"] == "PrusaSlicer G-code generation"
    assert result["time_minutes"] > 0 and result["filament_mass_g"] > 0


def test_plate_info_combines_every_object(tmp_path):
    """--info prints one block per object; the plate's totals need all of them."""
    plate = tmp_path / "plate.3mf"
    plate.write_bytes(b"")
    stdout = (
        "[plate.3mf]\nsize_x = 10\nsize_y = 20\nsize_z = 5\nnumber_of_facets = 100\nvolume = 1000\n"
        "[plate.3mf]\nsize_x = 30\nsize_y = 4\nsize_z = 50\nnumber_of_facets = 50\nvolume = 250.5\n"
    )
    with mock.patch("subprocess.run", return_value=subprocess.CompletedProcess([], 0, stdout=stdout)):
        info = _parse_model_info(str(plate), "prusaslicer")
    assert info == {"size_x": 30, "size_y": 20, "size_z": 50, "number_of_facets": 150, "volume": 1250.5}
