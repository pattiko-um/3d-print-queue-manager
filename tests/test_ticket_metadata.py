import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app import load_ticket_metadata_from_json, get_print_quantity_from_metadata


class TicketMetadataTests(unittest.TestCase):
    def test_load_ticket_metadata_includes_number_of_prints(self):
        with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as handle:
            json.dump({"number_of_prints": 3}, handle)
            temp_path = handle.name

        try:
            metadata = load_ticket_metadata_from_json(Path(temp_path))
            self.assertEqual(metadata["number_of_prints"], 3)
        finally:
            Path(temp_path).unlink(missing_ok=True)

    def test_get_print_quantity_from_metadata_uses_number_of_prints(self):
        self.assertEqual(get_print_quantity_from_metadata({"number_of_prints": 4}), 4)
        self.assertEqual(get_print_quantity_from_metadata({}), 1)
        self.assertEqual(get_print_quantity_from_metadata({"number_of_prints": 0}), 1)


if __name__ == "__main__":
    unittest.main()
