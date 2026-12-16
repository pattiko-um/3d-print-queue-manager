"""Shared fixtures, built on the real tickets in tests/data.

tests/data is gitignored (it's real ticket data), so tests that need it skip
when it's missing. Each test gets its own copy, since closing a ticket moves
its folder and scanning can add or remove files.

Tests that need PrusaSlicer are marked `slicer` and run when PRUSA_SLICER_PATH
(from the environment or .env) points at an installed copy.
"""

import json
import shutil
from pathlib import Path

import pytest
from dotenv import load_dotenv

from printqueue import BASE_DIR, create_app, env_path

DATA_DIR = Path(__file__).parent / "data"

load_dotenv(BASE_DIR / ".env")
SLICER_PATH = env_path("PRUSA_SLICER_PATH")
HAS_SLICER = bool(SLICER_PATH and SLICER_PATH.exists())


def pytest_collection_modifyitems(items):
    skip = pytest.mark.skip(reason="PrusaSlicer not installed (set PRUSA_SLICER_PATH)")
    for item in items:
        if "slicer" in item.keywords and not HAS_SLICER:
            item.add_marker(skip)


@pytest.fixture
def print_root(tmp_path):
    """A private copy of tests/data to use as PRINT_ROOT_DIR."""
    if not any(DATA_DIR.glob("*/ticket-data.json")):
        pytest.skip("no real ticket data in tests/data")
    root = tmp_path / "prints"
    shutil.copytree(DATA_DIR, root, ignore=shutil.ignore_patterns(".DS_Store"))
    return root


def _ticket_dir(root, model_glob):
    matches = sorted({p.parent for p in root.glob(f"*/{model_glob}")})
    if not matches:
        pytest.skip(f"no ticket in tests/data has a top-level {model_glob}")
    return matches[0]


@pytest.fixture
def stl_ticket(print_root):
    """The ticket whose models are loose STL attachments."""
    return _ticket_dir(print_root, "*.stl")


@pytest.fixture
def plate_ticket(print_root):
    """The ticket with a prepared 3MF plate (and source parts in a subfolder)."""
    return _ticket_dir(print_root, "*.3mf")


def ticket_json(ticket_dir):
    return json.loads((ticket_dir / "ticket-data.json").read_text())


def ticket_id(ticket_dir):
    return int(ticket_dir.name.split(" - ")[0])


@pytest.fixture
def make_app(tmp_path, print_root):
    """Build an app on a fresh database. Without slicer=True, PrusaSlicer is off."""
    def make(slicer=False):
        return create_app({
            "TESTING": True,
            "DB_PATH": tmp_path / "test.db",
            "PRINT_ROOT_DIR": print_root,
            "PRUSA_SLICER_PATH": SLICER_PATH if slicer else None,
        })
    return make


@pytest.fixture
def client(make_app):
    return make_app().test_client()


def run_import(client):
    """POST the import and return its final summary."""
    lines = client.post("/api/import-from-directory").get_data(as_text=True).splitlines()
    return json.loads(lines[-1])["summary"]
