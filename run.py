"""Single command to start everything:  python run.py

Starts the mock accounting API (accounting_api.py, unmodified, port 8080) as a child
process, then the intake app (FastAPI + built React UI) on $PORT (default 8000).
Used both locally and as the container entrypoint on Cloud Run.
"""

import os
import shutil
import signal
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent
ACCOUNTING_PORT = 8080  # fixed inside accounting_api.py, which we may not modify


def build_frontend_if_missing() -> None:
    if (ROOT / "frontend" / "dist" / "index.html").exists():
        return
    npm = shutil.which("npm")
    if not npm:
        print("! frontend/dist missing and npm not found: UI will not be served (API still works).")
        return
    print("> building frontend (first run only)…")
    subprocess.run([npm, "ci"], cwd=ROOT / "frontend", check=True)
    subprocess.run([npm, "run", "build"], cwd=ROOT / "frontend", check=True)


def wait_for(url: str, timeout: float = 15) -> bool:
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            with urllib.request.urlopen(url, timeout=1) as r:
                if r.status == 200:
                    return True
        except OSError:
            time.sleep(0.3)
    return False


def main() -> None:
    port = int(os.environ.get("PORT", "8000"))
    if port == ACCOUNTING_PORT:
        sys.exit(f"PORT={port} clashes with the accounting API. On Cloud Run deploy with --port 8000.")

    build_frontend_if_missing()

    accounting = None
    if wait_for(f"http://127.0.0.1:{ACCOUNTING_PORT}/health", timeout=1):
        # Someone (e.g. a reviewer) already runs their own accounting_api.py: use that one.
        print(f"> accounting API already running on :{ACCOUNTING_PORT}, using it")
    elif os.environ.get("START_ACCOUNTING_API", "1") == "1":
        print(f"> starting mock accounting API on :{ACCOUNTING_PORT}")
        accounting = subprocess.Popen([sys.executable, str(ROOT / "accounting_api.py")], cwd=ROOT)
        if not wait_for(f"http://127.0.0.1:{ACCOUNTING_PORT}/health"):
            accounting.terminate()
            sys.exit("accounting API did not come up (is port 8080 already in use?)")

    def stop(*_):
        if accounting and accounting.poll() is None:
            accounting.terminate()
        sys.exit(0)

    signal.signal(signal.SIGTERM, stop)
    print(f"> intake app on http://localhost:{port}")
    try:
        import uvicorn

        sys.path.insert(0, str(ROOT / "backend"))
        uvicorn.run("app.main:app", host="0.0.0.0", port=port, log_level="info")
    finally:
        stop()


if __name__ == "__main__":
    main()
