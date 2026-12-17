"""PrintQueue: a local 3D print ticket manager (Flask + SQLite)."""

import os
from pathlib import Path

from dotenv import load_dotenv
from flask import Flask, send_from_directory

from db.init_db import init_db
from printqueue import database, prints, tickets
from printqueue.folder_import import reimport_command

BASE_DIR = Path(__file__).resolve().parent.parent


def env_path(name):
    """A path from the environment, allowing quotes, ~ and $VARS; None if unset."""
    raw = (os.getenv(name) or "").strip().strip("\"'").strip()
    if not raw:
        return None
    return Path(os.path.normpath(os.path.expanduser(os.path.expandvars(raw))))


def create_app(config=None):
    """Build the app. `config` overrides the settings read from .env (tests use this)."""
    load_dotenv(BASE_DIR / ".env")

    app = Flask(__name__, static_folder=str(BASE_DIR / "static"))
    app.config.update(
        DB_PATH=BASE_DIR / "db" / "printqueue.db",
        PRINT_ROOT_DIR=env_path("PRINT_ROOT_DIR"),
        PRUSA_SLICER_PATH=env_path("PRUSA_SLICER_PATH"),
        SLICER_CONFIG=BASE_DIR / "prusa_configs" / "default.ini",
    )
    app.config.update(config or {})

    if app.config["PRINT_ROOT_DIR"]:
        Path(app.config["PRINT_ROOT_DIR"]).mkdir(parents=True, exist_ok=True)
    init_db(app.config["DB_PATH"])
    app.teardown_appcontext(database.close_db)

    # The frontend's views; app.js picks the one the URL names.
    @app.route("/")
    @app.route("/complete")
    @app.route("/tickets/<int:ticket_id>")
    def index(ticket_id=None):
        return send_from_directory(str(BASE_DIR), "index.html")

    app.register_blueprint(tickets.bp)
    app.register_blueprint(prints.bp)
    app.cli.add_command(reimport_command)
    return app
