"""The HTTP API, driven over a copy of the real tickets in tests/data."""

import json
import os
import shutil
import tempfile
import time
from unittest import mock

import pytest

from conftest import run_import, ticket_id, ticket_json
from printqueue import BASE_DIR
from printqueue.slicer import read_config

DEFAULT_CONFIG = BASE_DIR / "prusa_configs" / "default.ini"


def get_ticket(client, tid):
    return client.get(f"/api/tickets/{tid}").get_json()


def print_named(ticket, filename):
    return next(p for p in ticket["prints"] if p["filename"] == filename)


# ---------------------------------------------------------------------------
# Import
# ---------------------------------------------------------------------------

def test_import_creates_a_ticket_per_folder(client, print_root):
    summary = run_import(client)

    folders = [p.parent for p in print_root.glob("*/ticket-data.json")]
    assert summary["created_tickets"] == len(folders)
    assert {t["id"] for t in client.get("/api/tickets").get_json()} == {ticket_id(f) for f in folders}


def test_import_fills_ticket_from_ticket_data(client, stl_ticket):
    run_import(client)
    raw = ticket_json(stl_ticket)
    ticket = get_ticket(client, ticket_id(stl_ticket))

    assert ticket["title"] == raw["title"]
    assert ticket["requester"] == raw["requestor_full_name"]
    assert ticket["username"] == raw["requestor_username"]
    assert ticket["external_ticket_id"] == int(raw["request_id"])
    assert ticket["ticket_url"].endswith(f"TicketID={raw['request_id']}")
    assert ticket["filament"] == raw["custom_attributes"]["filament_type_3d_printing"]
    assert ticket["layer_height"] == str(raw["custom_attributes"]["layer_height"])
    assert ticket["status"] == "received"


def test_import_adds_each_attachment_as_a_print(client, stl_ticket):
    run_import(client)
    raw = ticket_json(stl_ticket)
    ticket = get_ticket(client, ticket_id(stl_ticket))

    assert sorted(p["filename"] for p in ticket["prints"]) == sorted(a["name"] for a in raw["attachments"])
    for p in ticket["prints"]:
        assert p["quantity"] == raw["custom_attributes"]["number_of_prints"]
        assert p["status"] == "to_do"
        assert p["time_minutes"] > 0  # geometry fallback: the slicer is off here
        assert p["config"]["method"] == "geometry heuristic (fallback)"
    assert ticket["total_time_minutes"] == pytest.approx(sum(p["time_minutes"] * p["quantity"] for p in ticket["prints"]))


def test_import_keeps_going_past_a_file_it_cannot_estimate(client, plate_ticket):
    summary = run_import(client)

    plate = next(plate_ticket.glob("*.3mf")).name
    assert {"file": plate, "error": "PrusaSlicer path not configured"} in summary["errors"]
    ticket = get_ticket(client, ticket_id(plate_ticket))
    assert [p["filename"] for p in ticket["prints"]] == [plate]
    assert ticket["prints"][0]["parse_error"] == "PrusaSlicer path not configured"
    assert summary["added_prints"] == sum(len(t["prints"]) for t in summary["tickets"])


def test_import_skips_tickets_already_imported(client):
    first = run_import(client)
    second = run_import(client)
    assert second["created_tickets"] == 0
    assert second["skipped_tickets"] == first["created_tickets"]
    assert second["added_prints"] == 0


# ---------------------------------------------------------------------------
# Ticket status and the archive folder
# ---------------------------------------------------------------------------

def test_closing_a_ticket_archives_its_folder(client, print_root, stl_ticket):
    run_import(client)
    tid = ticket_id(stl_ticket)

    closed = client.patch(f"/api/tickets/{tid}", json={"status": "closed"}).get_json()
    assert closed["status"] == "closed" and closed["closed_at"]
    assert (print_root / "archive" / stl_ticket.name).is_dir()
    assert not stl_ticket.exists()

    reopened = client.patch(f"/api/tickets/{tid}", json={"status": "received"}).get_json()
    assert reopened["closed_at"] is None
    assert stl_ticket.is_dir()


def test_status_aliases(client, stl_ticket):
    run_import(client)
    tid = ticket_id(stl_ticket)
    assert client.patch(f"/api/tickets/{tid}", json={"status": "in_progress"}).get_json()["status"] == "in_process"
    assert client.patch(f"/api/tickets/{tid}", json={"status": "delivered"}).get_json()["status"] == "closed"


def test_update_ticket_needs_known_fields(client, stl_ticket):
    run_import(client)
    response = client.patch(f"/api/tickets/{ticket_id(stl_ticket)}", json={"username": "x"})
    assert response.status_code == 400


# ---------------------------------------------------------------------------
# Scan for updates
# ---------------------------------------------------------------------------

def scan(client, tid):
    response = client.post(f"/api/tickets/{tid}/scan-for-updates")
    assert response.status_code == 200, response.get_json()
    return response.get_json()["summary"]


def test_scan_with_no_changes(client, stl_ticket):
    run_import(client)
    assert scan(client, ticket_id(stl_ticket)) == {"added": [], "updated": [], "removed": [], "errors": []}


def test_scan_adds_removes_and_updates_files(client, stl_ticket):
    run_import(client)
    tid = ticket_id(stl_ticket)
    stls = sorted(stl_ticket.glob("*.stl"))
    changed, removed = stls[0], stls[1]

    client.patch(f"/api/prints/{print_named(get_ticket(client, tid), changed.name)['id']}", json={"status": "complete"})
    shutil.copy(stls[2], stl_ticket / "extra-copy.stl")
    removed.unlink()
    future = time.time() + 5
    os.utime(changed, (future, future))

    summary = scan(client, tid)

    assert summary["added"] == ["extra-copy.stl"]
    assert summary["removed"] == [removed.name]
    assert summary["updated"] == [changed.name]
    ticket = get_ticket(client, tid)
    assert print_named(ticket, changed.name)["status"] == "to_do"
    assert {p["filename"] for p in ticket["prints"]} == {p.name for p in stl_ticket.glob("*.stl")}


def test_scan_finds_a_closed_tickets_archived_folder(client, stl_ticket):
    run_import(client)
    tid = ticket_id(stl_ticket)
    client.patch(f"/api/tickets/{tid}", json={"status": "closed"})
    assert scan(client, tid)["removed"] == []


def test_scan_ticket_without_folder(client):
    tid = client.post("/api/tickets", json={"title": "Walk-in", "external_ticket_id": 1}).get_json()["id"]
    assert client.post(f"/api/tickets/{tid}/scan-for-updates").status_code == 404


# ---------------------------------------------------------------------------
# Prints: quantities and progress
# ---------------------------------------------------------------------------

@pytest.fixture
def one_print(client, stl_ticket):
    run_import(client)
    tid = ticket_id(stl_ticket)
    return tid, get_ticket(client, tid)["prints"][0]


def test_changing_quantity_updates_totals(client, one_print):
    tid, p = one_print
    before = get_ticket(client, tid)["total_time_minutes"]
    after = client.patch(f"/api/prints/{p['id']}", json={"quantity": p["quantity"] + 2}).get_json()
    assert after["total_time_minutes"] == pytest.approx(before + 2 * p["time_minutes"])
    assert after["print_count"] == get_ticket(client, tid)["print_count"]


@pytest.mark.parametrize("body", [{"quantity": 0}, {"quantity_completed": -1}, {"quantity_completed": 99}, {}])
def test_invalid_print_updates(client, one_print, body):
    _, p = one_print
    assert client.patch(f"/api/prints/{p['id']}", json=body).status_code == 400


def test_prints_cannot_be_awaiting_input(client, one_print):
    _, p = one_print
    assert client.patch(f"/api/prints/{p['id']}", json={"status": "awaiting_input"}).status_code == 400
    assert client.patch(f"/api/prints/{p['id']}", json={"status": "printing"}).status_code == 200


def test_ticket_date_comes_from_ticket_data(client, stl_ticket):
    data = ticket_json(stl_ticket)
    data["created_date"] = "2026-11-02T14:30:00Z"
    (stl_ticket / "ticket-data.json").write_text(json.dumps(data))
    run_import(client)
    assert get_ticket(client, ticket_id(stl_ticket))["requested_at"] == "2026-11-02T14:30:00Z"


def test_ticket_date_is_empty_when_ticket_data_has_none(client, stl_ticket):
    run_import(client)
    assert get_ticket(client, ticket_id(stl_ticket))["requested_at"] is None


def test_completing_copies_one_at_a_time(client, one_print):
    tid, p = one_print
    client.patch(f"/api/prints/{p['id']}", json={"quantity": 2})
    before = get_ticket(client, tid)["remaining_prints"]

    assert client.post(f"/api/prints/{p['id']}/decrement-completed").status_code == 400
    assert client.post(f"/api/prints/{p['id']}/increment-completed").get_json()["remaining_prints"] == before - 1
    assert client.post(f"/api/prints/{p['id']}/increment-completed").get_json()["remaining_prints"] == before - 2
    assert client.post(f"/api/prints/{p['id']}/increment-completed").status_code == 400
    assert client.post(f"/api/prints/{p['id']}/decrement-completed").get_json()["remaining_prints"] == before - 1


def test_delete_print(client, one_print):
    tid, p = one_print
    count = len(get_ticket(client, tid)["prints"])
    assert len(client.delete(f"/api/prints/{p['id']}").get_json()["prints"]) == count - 1
    assert client.delete(f"/api/prints/{p['id']}").status_code == 404


def test_add_print_by_path(client, plate_ticket, stl_ticket):
    run_import(client)
    stl = next(stl_ticket.glob("*.stl"))
    response = client.post(f"/api/tickets/{ticket_id(plate_ticket)}/prints", json={"filepath": str(stl)})
    assert response.status_code == 201
    assert stl.name in [p["filename"] for p in response.get_json()["prints"]]
    assert client.post(f"/api/tickets/{ticket_id(plate_ticket)}/prints", json={"filepath": "/nope.stl"}).status_code == 404


def test_stats_add_up_every_ticket(client):
    run_import(client)
    tickets = [get_ticket(client, t["id"]) for t in client.get("/api/tickets").get_json()]
    stats = client.get("/api/stats").get_json()
    assert stats["tickets"] == {"received": len(tickets)}
    assert stats["total_time_minutes"] == pytest.approx(sum(t["total_time_minutes"] for t in tickets))
    assert stats["total_filament_g"] == pytest.approx(sum(t["total_filament_g"] for t in tickets))


def test_serves_the_frontend(tmp_path):
    from printqueue import create_app
    client = create_app({"DB_PATH": tmp_path / "test.db", "PRINT_ROOT_DIR": None}).test_client()
    for view in ("/", "/complete", "/tickets/11685939"):
        assert b"/static/app.js" in client.get(view).data, view
    assert client.get("/tickets/not-a-number").status_code == 404
    assert client.get("/static/app.js").status_code == 200
    assert client.get("/static/style.css").status_code == 200


def test_not_found(client):
    assert client.get("/api/tickets/999").status_code == 404
    assert client.patch("/api/prints/999", json={"quantity": 1}).status_code == 404
    assert client.post("/api/prints/999/reanalyze").status_code == 404
    assert client.post("/api/tickets", json={}).status_code == 400


# ---------------------------------------------------------------------------
# With PrusaSlicer
# ---------------------------------------------------------------------------

@pytest.mark.slicer
def test_import_with_slicer_estimates_everything(make_app, stl_ticket):
    client = make_app(slicer=True).test_client()
    summary = run_import(client)

    assert summary["errors"] == []
    for t in summary["tickets"]:
        for p in t["prints"]:
            assert p["config"]["method"] == "PrusaSlicer G-code generation", p["filename"]
            assert p["time_minutes"] > 0 and p["filament_mass_g"] > 0

    layer_height = str(ticket_json(stl_ticket)["custom_attributes"]["layer_height"])
    for p in get_ticket(client, ticket_id(stl_ticket))["prints"]:
        assert p["config"]["ticket_settings"]["layer_height"] == layer_height


@pytest.mark.slicer
def test_reanalyze_with_slicer(make_app, stl_ticket):
    client = make_app().test_client()
    run_import(client)
    p = get_ticket(client, ticket_id(stl_ticket))["prints"][0]
    assert p["config"]["method"] == "geometry heuristic (fallback)"

    client = make_app(slicer=True).test_client()
    updated = print_named(client.post(f"/api/prints/{p['id']}/reanalyze").get_json(), p["filename"])
    assert updated["config"]["method"] == "PrusaSlicer G-code generation"
    assert updated["time_minutes"] < p["time_minutes"]  # the fallback overestimates


# ---------------------------------------------------------------------------
# Open in PrusaSlicer
# ---------------------------------------------------------------------------

def open_in_prusaslicer(client, ticket_dir):
    """Run the open route with PrusaSlicer's launch captured. Returns (response, config, argv)."""
    pid = get_ticket(client, ticket_id(ticket_dir))["prints"][0]["id"]
    with mock.patch("printqueue.prints.subprocess.Popen") as popen:
        response = client.post(f"/api/prints/{pid}/open-in-prusaslicer")
    body = response.get_json()
    if response.status_code != 200:
        return body, None, None
    config = read_config(body["config_path"])
    if body["config_path"].startswith(tempfile.gettempdir()):
        os.unlink(body["config_path"])
    return body, config, popen.call_args.args[0]


def set_ticket_filament(ticket_dir, filament):
    path = ticket_dir / "ticket-data.json"
    data = json.loads(path.read_text())
    data["custom_attributes"]["filament_type_3d_printing"] = filament
    path.write_text(json.dumps(data))


@pytest.mark.slicer
def test_open_selects_the_generic_filament_profile(make_app, stl_ticket):
    set_ticket_filament(stl_ticket, "PETG")
    client = make_app(slicer=True).test_client()
    run_import(client)

    body, config, argv = open_in_prusaslicer(client, stl_ticket)

    assert "warning" not in body
    assert config["filament_settings_id"].startswith('"Generic PETG @')
    assert config["filament_type"] == "PETG"
    assert config["filament_density"] == "1.27"
    assert body["message"] == f"Opened in PrusaSlicer with {config['filament_settings_id'].strip(chr(34))}"
    # The ticket's other settings and the default config's customizations come along.
    assert config["layer_height"] == str(ticket_json(stl_ticket)["custom_attributes"]["layer_height"])
    assert config["support_material"] == read_config(DEFAULT_CONFIG)["support_material"]
    assert argv[1:3] == ["--load", body["config_path"]]


@pytest.mark.slicer
def test_open_warns_when_there_is_no_generic_profile(make_app, stl_ticket):
    set_ticket_filament(stl_ticket, "PC")
    client = make_app(slicer=True).test_client()
    run_import(client)

    body, config, _ = open_in_prusaslicer(client, stl_ticket)

    assert "Generic PC" in body["warning"]
    assert config["filament_type"] == "PC"


def test_open_needs_prusaslicer(client, stl_ticket):
    run_import(client)
    body, _, _ = open_in_prusaslicer(client, stl_ticket)
    assert body == {"error": "PrusaSlicer path not configured"}
