"""Reimporting active tickets: data from disk is refreshed, the queue's progress is kept."""

import shutil

from conftest import run_import, ticket_id, ticket_json
from printqueue.database import get_db
from printqueue.folder_import import reimport_active_tickets


def reimport(app, root):
    with app.app_context():
        return reimport_active_tickets(get_db(), root, log=lambda message: None)


def test_reimport_keeps_statuses_and_refreshes_ticket_data(make_app, print_root, stl_ticket):
    app = make_app()
    client = app.test_client()
    run_import(client)
    tid = ticket_id(stl_ticket)
    first = client.get(f"/api/tickets/{tid}").get_json()["prints"][0]

    # Progress made in the app, plus data an older import got wrong.
    client.patch(f"/api/tickets/{tid}", json={"status": "in_process", "priority": 3, "notes": "rush"})
    client.patch(f"/api/prints/{first['id']}", json={"status": "printing", "quantity": 4})
    client.patch(f"/api/prints/{first['id']}", json={"quantity_completed": 2})
    with app.app_context():
        db = get_db()
        db.execute("UPDATE tickets SET filament='', requester='' WHERE id=?", (tid,))
        db.execute("UPDATE prints SET time_minutes=NULL, filament_mass_g=NULL WHERE id=?", (first["id"],))
        db.commit()

    summary = reimport(app, print_root)

    ticket = client.get(f"/api/tickets/{tid}").get_json()
    refreshed = next(p for p in ticket["prints"] if p["id"] == first["id"])
    raw = ticket_json(stl_ticket)
    assert summary["updated_tickets"] == len(list(print_root.glob("*/ticket-data.json")))
    assert summary["created_tickets"] == summary["added_prints"] == 0
    assert (ticket["status"], ticket["priority"], ticket["notes"]) == ("in_process", 3, "rush")
    assert ticket["filament"] == raw["custom_attributes"]["filament_type_3d_printing"]
    assert ticket["requester"] == raw["requestor_full_name"]
    assert (refreshed["status"], refreshed["quantity"], refreshed["quantity_completed"]) == ("printing", 4, 2)
    assert refreshed["time_minutes"] == first["time_minutes"]
    assert refreshed["filament_mass_g"] == first["filament_mass_g"]


def test_reimport_imports_new_folders_and_new_files(make_app, print_root, stl_ticket, plate_ticket):
    app = make_app()
    client = app.test_client()
    run_import(client)
    client.delete(f"/api/tickets/{ticket_id(plate_ticket)}")
    model = next(stl_ticket.glob("*.stl"))
    shutil.copy(model, stl_ticket / f"copy of {model.name}")

    summary = reimport(app, print_root)

    assert summary["created_tickets"] == 1
    assert summary["added_prints"] == 1 + len(list(plate_ticket.glob("*.3mf")))
    filenames = [p["filename"] for p in client.get(f"/api/tickets/{ticket_id(stl_ticket)}").get_json()["prints"]]
    assert f"copy of {model.name}" in filenames


def test_reimport_reports_missing_files_without_deleting(make_app, print_root, stl_ticket):
    app = make_app()
    client = app.test_client()
    run_import(client)
    model = next(stl_ticket.glob("*.stl"))
    model.unlink()

    summary = reimport(app, print_root)

    tid = ticket_id(stl_ticket)
    assert summary["missing_files"] == [{"ticket_id": tid, "file": model.name}]
    assert model.name in [p["filename"] for p in client.get(f"/api/tickets/{tid}").get_json()["prints"]]


def test_reimport_leaves_closed_tickets_alone(make_app, print_root, stl_ticket):
    app = make_app()
    client = app.test_client()
    run_import(client)
    tid = ticket_id(stl_ticket)
    client.patch(f"/api/tickets/{tid}", json={"status": "closed"})
    with app.app_context():
        get_db().execute("UPDATE tickets SET filament='' WHERE id=?", (tid,))
        get_db().commit()

    reimport(app, print_root)

    ticket = client.get(f"/api/tickets/{tid}").get_json()
    assert (ticket["status"], ticket["filament"]) == ("closed", "")


def test_reimport_command_backs_up_first(make_app, tmp_path):
    app = make_app()
    result = app.test_cli_runner().invoke(args=["reimport"])

    assert result.exit_code == 0, result.output
    assert "Backed up the database" in result.output
    assert len(list(tmp_path.glob("test.backup-*.db"))) == 1
