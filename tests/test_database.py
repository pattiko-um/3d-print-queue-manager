"""Storing estimates and adding up a ticket's prints."""

import pytest

from printqueue import create_app
from printqueue.database import get_db, insert_print, print_totals, update_print_analysis

ANALYSIS = {
    "size_x_mm": 20, "size_y_mm": 20, "size_z_mm": 10, "volume_mm3": 4000,
    "has_overhangs": True, "overhang_area_mm2": 50, "support_vol_mm3": 120,
    "layer_count": 50, "filament_mass_g": 5.2, "time_minutes": 30, "time_formatted": "30m",
    "config": {"method": "PrusaSlicer G-code generation"},
}


@pytest.fixture
def db(tmp_path):
    app = create_app({"DB_PATH": tmp_path / "test.db", "PRINT_ROOT_DIR": None})
    with app.app_context():
        db = get_db()
        db.execute(
            "INSERT INTO tickets (id, title, status, created_at, updated_at) VALUES (1, 'Test', 'received', '', '')"
        )
        yield db


def test_insert_print_stores_analysis_and_extras(db):
    insert_print(db, 1, "/models/part.stl", ANALYSIS, quantity=3)
    row = db.execute("SELECT * FROM prints").fetchone()
    assert row["filename"] == "part.stl"
    assert row["status"] == "to_do"
    assert row["quantity"] == 3
    assert row["time_minutes"] == 30
    assert "PrusaSlicer" in row["config_json"]
    assert row["parse_error"] is None


def test_insert_print_records_estimate_errors(db):
    insert_print(db, 1, "/models/plate.3mf", {"error": "PrusaSlicer path not configured"})
    row = db.execute("SELECT * FROM prints").fetchone()
    assert row["parse_error"] == "PrusaSlicer path not configured"
    assert row["time_minutes"] is None


def test_update_print_analysis_replaces_every_field(db):
    insert_print(db, 1, "/models/part.stl", ANALYSIS)
    pid = db.execute("SELECT id FROM prints").fetchone()["id"]

    update_print_analysis(db, pid, {"has_overhangs": False, "time_minutes": 12}, status="complete")

    row = db.execute("SELECT * FROM prints WHERE id=?", (pid,)).fetchone()
    assert row["time_minutes"] == 12
    assert row["status"] == "complete"
    assert row["has_overhangs"] == 0
    assert row["overhang_area_mm2"] is None
    assert row["support_vol_mm3"] is None


def _print(minutes, grams, quantity=1, done=0, status="to_do"):
    return {"time_minutes": minutes, "filament_mass_g": grams, "quantity": quantity,
            "quantity_completed": done, "status": status}


def test_print_totals_count_every_copy():
    totals = print_totals([
        _print(60, 20, quantity=3, done=1),      # 2 copies left
        _print(30, 10, quantity=2, status="complete"),
        _print(None, None),                       # not estimated yet
    ])
    assert totals == {
        "print_count": 6,
        "total_time_minutes": 60 * 3 + 30 * 2,
        "total_filament_g": 20 * 3 + 10 * 2,
        "remaining_prints": 2 + 1,
        "remaining_time_minutes": 60 * 2,
        "remaining_filament_g": 20 * 2,
    }


def test_print_totals_of_nothing():
    assert set(print_totals([]).values()) == {0}
