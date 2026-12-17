"""Reading ticket folders and ticket-data.json, checked against the real tickets."""

import json

from conftest import ticket_id, ticket_json
from printqueue.ticket_files import (
    find_ticket_data_file, find_ticket_directory, get_print_quantity_from_metadata,
    load_ticket_metadata, move_ticket_directory, scan_print_root,
)


def test_scan_finds_every_ticket_folder(print_root):
    folders = {f["ticket_id"]: f for f in scan_print_root(print_root)}
    expected = {ticket_id(p.parent) for p in print_root.glob("*/ticket-data.json")}
    assert set(folders) == expected
    for folder in folders.values():
        assert folder["title"] and folder["username"]
        assert folder["username"] in folder["directory"].name


def test_scan_lists_the_attachments(stl_ticket, print_root):
    folder = next(f for f in scan_print_root(print_root) if f["directory"] == stl_ticket)
    attachments = {a["name"] for a in ticket_json(stl_ticket)["attachments"]}
    assert {f.name for f in folder["files"]} == attachments


def test_scan_skips_source_parts_in_subfolders(plate_ticket, print_root):
    assert list(plate_ticket.glob("*/*.stp")), "expected source parts in a subfolder"
    folder = next(f for f in scan_print_root(print_root) if f["directory"] == plate_ticket)
    assert [f.suffix for f in folder["files"]] == [".3mf"]


def test_scan_of_missing_root_is_empty(tmp_path):
    assert scan_print_root(tmp_path / "nope") == []
    assert scan_print_root(None) == []


def test_metadata_reads_the_export_format(stl_ticket):
    raw = ticket_json(stl_ticket)
    custom = raw["custom_attributes"]
    metadata = load_ticket_metadata(find_ticket_data_file(stl_ticket))

    assert metadata["request_id"] == raw["request_id"]
    assert metadata["requester"] == raw["requestor_full_name"]
    assert metadata["username"] == raw["requestor_username"]
    assert metadata["responsible"] == raw["responsible"]
    assert metadata["filament"] == custom["filament_type_3d_printing"]
    assert metadata["infill_density"] == custom["infill_density"]
    assert metadata["layer_height"] == custom["layer_height"]
    assert metadata["number_of_prints"] == custom["number_of_prints"]


def test_metadata_without_custom_attributes(plate_ticket):
    raw = ticket_json(plate_ticket)
    assert raw["custom_attributes"] == {}
    metadata = load_ticket_metadata(find_ticket_data_file(plate_ticket))
    assert metadata["requester"] == raw["requestor_full_name"]
    assert metadata["filament"] == ""
    assert metadata["layer_height"] == ""
    assert metadata["number_of_prints"] == 1


def test_metadata_accepts_older_key_names(tmp_path):
    path = tmp_path / "ticket.json"
    path.write_text(json.dumps({
        "requestorFullName": "A Person",
        "custom_attributes": {"filamenttype_3d_printing": "PETG", "number_of_prints": "3"},
    }))
    metadata = load_ticket_metadata(path)
    assert metadata["requester"] == "A Person"
    assert metadata["filament"] == "PETG"
    assert metadata["number_of_prints"] == 3


def test_unreadable_metadata_is_empty(tmp_path):
    (tmp_path / "bad.json").write_text("{not json")
    assert load_ticket_metadata(tmp_path / "bad.json") == {}
    assert load_ticket_metadata(None) == {}


def test_print_quantity():
    assert get_print_quantity_from_metadata({"number_of_prints": 4}) == 4
    assert get_print_quantity_from_metadata({"custom_attributes": {"number_of_prints": 2}}) == 2
    assert get_print_quantity_from_metadata({}) == 1
    assert get_print_quantity_from_metadata({"number_of_prints": 0}) == 1
    assert get_print_quantity_from_metadata({"number_of_prints": "lots"}) == 1


def test_closing_moves_folder_to_archive_and_back(stl_ticket, print_root):
    tid = ticket_id(stl_ticket)

    archived = move_ticket_directory(print_root, tid, "closed")
    assert archived == print_root / "archive" / stl_ticket.name
    assert not stl_ticket.exists()
    assert find_ticket_directory(print_root, tid) == archived

    reopened = move_ticket_directory(print_root, tid, "received")
    assert reopened == stl_ticket
    assert find_ticket_directory(print_root, tid) == stl_ticket


def test_find_unknown_ticket(print_root):
    assert find_ticket_directory(print_root, 1) is None
    assert move_ticket_directory(print_root, 1, "closed") is None
