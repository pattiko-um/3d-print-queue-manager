import shutil
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import app
from db.init_db import init_db

MIGRATIONS = Path(app.BASE_DIR) / "db" / "migrations"

ANALYSIS = {
    "size_x_mm": 20, "size_y_mm": 20, "size_z_mm": 10, "volume_mm3": 4000,
    "has_overhangs": True, "overhang_area_mm2": 50, "support_vol_mm3": 120,
    "layer_count": 50, "filament_mass_g": 5.2, "time_minutes": 30, "time_formatted": "30m",
    "config": {"method": "PrusaSlicer G-code generation"},
}


class TempAppTestCase(unittest.TestCase):
    """A fresh database and print root for each test."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        db_dir = self.tmp / "db"
        shutil.copytree(MIGRATIONS, db_dir / "migrations")
        self.db_path = db_dir / "printqueue.db"
        init_db(self.db_path)
        self.print_root = self.tmp / "prints"
        self.print_root.mkdir()

        patches = [
            mock.patch.object(app, "DB_PATH", self.db_path),
            mock.patch.object(app, "PRINT_ROOT_DIR", self.print_root),
        ]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        self.addCleanup(shutil.rmtree, self.tmp)

    def connect(self):
        db = sqlite3.connect(str(self.db_path))
        db.row_factory = sqlite3.Row
        return db

    def add_ticket(self, db, ticket_id=123):
        ts = app.now_iso()
        db.execute(
            "INSERT INTO tickets (id, title, external_ticket_id, status, created_at, updated_at) VALUES (?,?,?,?,?,?)",
            (ticket_id, "Test", ticket_id, "received", ts, ts),
        )
        db.commit()
        return ticket_id


class PrintStorageTests(TempAppTestCase):
    def test_insert_print_stores_analysis_and_extras(self):
        db = self.connect()
        tid = self.add_ticket(db)
        app.insert_print(db, tid, "/models/part.stl", ANALYSIS, quantity=3)

        row = db.execute("SELECT * FROM prints").fetchone()
        self.assertEqual(row["filename"], "part.stl")
        self.assertEqual(row["status"], "to_do")
        self.assertEqual(row["quantity"], 3)
        self.assertEqual(row["time_minutes"], 30)
        self.assertIn("PrusaSlicer", row["config_json"])
        self.assertIsNone(row["parse_error"])

    def test_update_print_analysis_replaces_overhang_fields(self):
        db = self.connect()
        tid = self.add_ticket(db)
        app.insert_print(db, tid, "/models/part.stl", ANALYSIS)
        pid = db.execute("SELECT id FROM prints").fetchone()["id"]

        app.update_print_analysis(db, pid, {"has_overhangs": False, "time_minutes": 12}, status="to_do")

        row = db.execute("SELECT * FROM prints WHERE id=?", (pid,)).fetchone()
        self.assertEqual(row["time_minutes"], 12)
        self.assertEqual(row["has_overhangs"], 0)
        self.assertIsNone(row["overhang_area_mm2"])
        self.assertIsNone(row["support_vol_mm3"])


class ScanForUpdatesTests(TempAppTestCase):
    def test_finds_closed_ticket_in_archive(self):
        db = self.connect()
        tid = self.add_ticket(db, 456)
        archived = self.print_root / "archive" / "456 - someone"
        archived.mkdir(parents=True)
        (archived / "part.stl").write_text("solid x\nendsolid x\n")

        with mock.patch.object(app, "scan_and_analyze_stl", return_value=ANALYSIS):
            response = app.app.test_client().post(f"/api/tickets/{tid}/scan-for-updates")

        self.assertEqual(response.status_code, 200, response.get_json())
        self.assertEqual(response.get_json()["summary"]["added"], ["part.stl"])


if __name__ == "__main__":
    unittest.main()
