import struct
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app import (
    BASE_DIR,
    canonical_filament_type,
    parse_leading_number,
    write_prusaslicer_custom_config,
)
from estimators.stl_estimator import analyze_stl_with_prusaslicer

DEFAULT_CONFIG = BASE_DIR / "prusa_configs" / "default.ini"


def write_cube_stl(path, size=20.0):
    """Write a closed binary STL cube."""
    s = size
    v = [(0, 0, 0), (s, 0, 0), (s, s, 0), (0, s, 0), (0, 0, s), (s, 0, s), (s, s, s), (0, s, s)]
    faces = [(0, 2, 1), (0, 3, 2), (4, 5, 6), (4, 6, 7), (0, 1, 5), (0, 5, 4),
             (1, 2, 6), (1, 6, 5), (2, 3, 7), (2, 7, 6), (3, 0, 4), (3, 4, 7)]
    with open(path, "wb") as f:
        f.write(b"\0" * 80 + struct.pack("<I", len(faces)))
        for a, b, c in faces:
            f.write(struct.pack("<3f", 0, 0, 0))
            for i in (a, b, c):
                f.write(struct.pack("<3f", *v[i]))
            f.write(b"\0\0")


def read_config(settings):
    with tempfile.TemporaryDirectory() as tmp:
        out = write_prusaslicer_custom_config(DEFAULT_CONFIG, settings, Path(tmp) / "c.ini")
        return Path(out).read_text()


class ParseHelperTests(unittest.TestCase):
    def test_parse_leading_number(self):
        self.assertEqual(parse_leading_number("15%"), 15.0)
        self.assertEqual(parse_leading_number("0.2 mm"), 0.2)
        self.assertEqual(parse_leading_number(".28mm"), 0.28)
        self.assertEqual(parse_leading_number(20), 20.0)
        self.assertIsNone(parse_leading_number(""))
        self.assertIsNone(parse_leading_number(None))
        self.assertIsNone(parse_leading_number("Default"))

    def test_canonical_filament_type(self):
        self.assertEqual(canonical_filament_type("PETG (Black)"), "PETG")
        self.assertEqual(canonical_filament_type("pla"), "PLA")
        self.assertEqual(canonical_filament_type("ASA - white"), "ASA")
        self.assertIsNone(canonical_filament_type("Silk rainbow"))
        self.assertIsNone(canonical_filament_type(""))


class CustomConfigTests(unittest.TestCase):
    def test_percent_and_unit_values_are_applied(self):
        content = read_config({"infill_density": "20%", "layer_height": "0.15 mm"})
        self.assertIn("fill_density = 0.2\n", content)
        self.assertIn("layer_height = 0.15\n", content)

    def test_filament_sets_type_and_density(self):
        content = read_config({"filament": "PETG (Black)"})
        self.assertIn("filament_type = PETG\n", content)
        self.assertIn("filament_density = 1.27\n", content)

    def test_unknown_filament_leaves_defaults(self):
        content = read_config({"filament": "Silk rainbow"})
        self.assertIn("filament_type = PLA\n", content)
        self.assertIn("filament_density = 1.24\n", content)


class StlFallbackTests(unittest.TestCase):
    def test_fallback_is_labelled(self):
        with tempfile.TemporaryDirectory() as tmp:
            stl = Path(tmp) / "cube.stl"
            write_cube_stl(stl)
            result = analyze_stl_with_prusaslicer(str(stl), None, str(DEFAULT_CONFIG))
        self.assertEqual(result["config"]["method"], "geometry heuristic (fallback)")
        self.assertEqual(result["config"]["fallback_reason"], "PrusaSlicer path not configured")
        self.assertGreater(result["time_minutes"], 0)


if __name__ == "__main__":
    unittest.main()
