"""Regenerate docs/screenshots from demo mode. Sample data only.

    pip install playwright   # optional dev tool, not an app dependency
    python scripts/take_screenshots.py [--chromium /path/to/chrome]

Uses a throwaway demo database in a temporary folder, a random secret key and a random
password that are never printed or saved, and a local server on 127.0.0.1 only. It walks
through the demo as a reviewer would: sign in, look up the harbour sample client, mark
its candidate a false match with a reason, open the evidence pack.
"""

import argparse
import io
import os
import secrets
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
OUT = ROOT / "docs" / "screenshots"
REASON = (
    "Year of birth 1988 v 1957 and nationality British v Exampleland differ. Not the listed person."
)


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--chromium", help="path to a Chromium binary for Playwright")
    args = ap.parse_args(argv)
    from playwright.sync_api import sync_playwright

    tmp = tempfile.mkdtemp(prefix="onboardcheck-demo-")
    password = secrets.token_urlsafe(18)
    env = {
        **os.environ,
        "ONBOARDCHECK_DEMO": "1",
        "DEMO_DATABASE_URL": f"sqlite+pysqlite:///{tmp}/demo.db",
        "ONBOARDCHECK_SECRET_KEY": secrets.token_urlsafe(48),
    }
    env.pop("ONBOARDCHECK_ENV", None)
    os.environ.update({k: env[k] for k in ("ONBOARDCHECK_DEMO", "DEMO_DATABASE_URL")})

    from scripts import manage_users, seed_demo

    seed_demo.main(["--reset"])
    sys.stdin = io.StringIO(password + "\n")
    manage_users.main(["create", "demo", "--name", "Demo Reviewer", "--password-stdin"])

    port = _free_port()
    base = f"http://127.0.0.1:{port}"
    server = subprocess.Popen(
        [
            sys.executable,
            "-m",
            "uvicorn",
            "app.main:app",
            "--host",
            "127.0.0.1",
            "--port",
            str(port),
        ],
        cwd=ROOT,
        env=env,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    try:
        for _ in range(50):
            try:
                urllib.request.urlopen(base + "/login", timeout=1)
                break
            except OSError:
                time.sleep(0.2)
        OUT.mkdir(parents=True, exist_ok=True)
        with sync_playwright() as p:
            browser = (
                p.chromium.launch(executable_path=args.chromium)
                if args.chromium
                else p.chromium.launch()
            )
            page = browser.new_page(viewport={"width": 1200, "height": 800})
            page.goto(base + "/")
            page.screenshot(path=OUT / "login.png")
            page.fill("input[name=username]", "demo")
            page.fill("input[name=password]", password)
            page.click("button[type=submit]")
            page.fill("input[name=q]", "example")
            page.click("form[action='/search'] button")
            page.locator("tr", has_text="EXAMPLE HARBOUR TRADING LTD").locator("button").click()
            check_url = page.url
            card = page.locator("[id^=hit-]").first
            card.locator("input[value=false_match]").check()
            card.locator("textarea[name=note]").fill(REASON)
            card.locator("button[type=submit]").click()
            page.goto(check_url + "/evidence")
            page.screenshot(path=OUT / "demo-evidence-pack.png", full_page=True)
            browser.close()
    finally:
        server.terminate()
        server.wait(timeout=10)
        from app.db import get_engine

        get_engine().dispose()
        shutil.rmtree(tmp, ignore_errors=True)
    for name in ("login.png", "demo-evidence-pack.png"):
        print(f"Wrote {(OUT / name).relative_to(ROOT)} (sample data)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
