"""Run PrintQueue locally: python app.py"""

import os

from printqueue import create_app

app = create_app()

if __name__ == "__main__":
    print("\n🖨️  PrintQueue running at http://localhost:5000")
    # Flask's debugger can run arbitrary code, so it's opt-in: FLASK_DEBUG=1
    debug = os.getenv("FLASK_DEBUG", "").strip().lower() in ("1", "true", "yes")
    app.run(debug=debug, port=5000)
