"""Capture dashboard screenshots into docs/screenshots/.

Needs a running API with a populated ledger (`make demo-reset && make api`)
and Playwright (`pip install playwright`). Uses the system Chrome when present
(PW_CHANNEL=chrome, the default) so no browser download is needed; set
PW_CHANNEL="" to use Playwright's bundled Chromium instead.

    python scripts/screenshots.py --base http://localhost:8000
"""

from __future__ import annotations

import argparse
import os
from pathlib import Path

from playwright.sync_api import Page, sync_playwright

OUT = Path("docs/screenshots")


def shot(page: Page, name: str) -> None:
    page.wait_for_timeout(600)
    page.screenshot(path=str(OUT / f"{name}.png"), full_page=True)
    print("saved", OUT / f"{name}.png")


def login(page: Page, base: str, user: str, portal: str) -> None:
    page.goto(base + "/")
    page.click(f'#login-form [data-portal="{portal}"]')
    page.fill("#login-user", user)
    page.fill("#login-pass", os.environ.get("DEMO_PASSWORD", "pharmadt"))
    page.click("#login-btn")
    page.wait_for_selector("#tabs button", state="attached")


def tab(page: Page, name: str) -> None:
    page.click(f'#tabs button[data-page="{name}"]')
    page.wait_for_timeout(800)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--base", default="http://localhost:8000")
    parser.add_argument("--days", default="120", help="length of the simulated run")
    parser.add_argument("--proof-seq", default=None, help="seq to prove; default: first anchored")
    args = parser.parse_args()
    OUT.mkdir(parents=True, exist_ok=True)

    channel = os.environ.get("PW_CHANNEL", "chrome") or None
    with sync_playwright() as pw:
        browser = pw.chromium.launch(channel=channel)
        page = browser.new_page(viewport={"width": 1440, "height": 900})

        page.goto(args.base + "/")
        shot(page, "01-login")

        login(page, args.base, "admin", "admin")
        page.wait_for_timeout(1500)
        shot(page, "02-admin-overview")

        tab(page, "simulation")
        page.fill("#days", args.days)
        page.click("#btn-run")
        page.wait_for_function(
            "() => !document.querySelector('#btn-run').disabled", timeout=180_000
        )
        page.wait_for_timeout(2500)
        shot(page, "03-simulation-run")

        tab(page, "agents")
        shot(page, "04-agents")

        tab(page, "ledger")
        page.click("#btn-verify")
        page.wait_for_selector("#chain-pill.ok, #chain-pill.bad", timeout=60_000)
        page.click("#btn-tamper")
        page.wait_for_function(
            "() => document.querySelector('#t3r').textContent !== '—'", timeout=120_000
        )
        seq = args.proof_seq or page.evaluate(
            """async () => {
                for (let s = 1; s < 200000; s += 64) {
                  const r = await fetch('/ledger/proof/' + (s + 63));
                  if (r.ok) return String(s + 63);
                }
                return '64';
            }"""
        )
        page.fill("#proof-seq", seq)
        page.click("#proof-form button")
        page.wait_for_selector("#proof-pill.ok, #proof-pill.bad", timeout=30_000)
        page.click("#fp-genuine")
        page.wait_for_timeout(500)
        page.click("#fp-forge")
        page.click("#fp-check")
        page.wait_for_selector("#fp-pill.ok, #fp-pill.bad", timeout=30_000)
        page.click("#trace-form button")
        page.wait_for_timeout(1000)
        shot(page, "05-ledger-verification")

        tab(page, "results")
        shot(page, "06-results")

        customer = browser.new_page(viewport={"width": 1440, "height": 900})
        login(customer, args.base, "customer", "customer")
        customer.wait_for_timeout(1500)
        shot(customer, "07-customer-portal")

        page.goto(args.base + "/docs")
        page.wait_for_selector(".swagger-ui")
        shot(page, "08-api-docs")
        browser.close()


if __name__ == "__main__":
    main()
