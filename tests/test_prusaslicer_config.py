import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app import normalize_prusaslicer_value


def test_normalize_prusaslicer_value_strips_default_suffix_and_invalid_chars():
    assert normalize_prusaslicer_value("Monotonic (default)") == "monotonic"
    assert normalize_prusaslicer_value("Gyroid (default)") == "gyroid"
    assert normalize_prusaslicer_value("Rectilinear") == "rectilinear"
