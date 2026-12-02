"""Runs in a SUBPROCESS (never inside the Flow's event loop): read-only look at the target's pages -> JSON on stdout.

Optional login with the test account (credentials arrive via environment variables, never argv). Only GET navigation to same-origin links;
links that look like logout are skipped.
"""
from __future__ import annotations

import json
import os
import sys
from urllib.parse import urlparse


def _settle(page) -> None:
    try:
        page.wait_for_load_state("networkidle", timeout=8000)
    except Exception:
        pass


def _snap(page, label: str, limit: int) -> dict:
    try:
        body = page.locator("body").aria_snapshot()
    except Exception:
        body = page.inner_text("body")
    return {"label": label, "url": page.url, "title": page.title(), "snapshot": body[:limit]}


def main() -> int:
    req = json.loads(sys.stdin.read() or "{}")
    base, max_pages, limit = req["base_url"], int(req.get("max_pages", 6)), int(req.get("limit", 3500))
    user, pw = os.environ.get("STLC_DISC_USER", ""), os.environ.get("STLC_DISC_PASS", "")
    out: dict = {"pages": [], "error": ""}
    try:
        from playwright.sync_api import sync_playwright
        with sync_playwright() as p:
            browser = p.chromium.launch()
            page = browser.new_page()
            page.set_default_timeout(10000)
            page.goto(base, wait_until="domcontentloaded")
            _settle(page)
            out["pages"].append(_snap(page, "landing page", limit))
            if user and pw:
                pwd = page.locator("input[type=password]")
                if pwd.count():
                    field = page.locator("input:not([type=password]):not([type=hidden]):not([type=checkbox]):not([type=radio])").first
                    field.fill(user)
                    pwd.first.fill(pw)
                    pwd.first.press("Enter")
                    _settle(page)
                    out["pages"].append(_snap(page, "after login with the test account", limit))
            host, seen = urlparse(base).netloc, {page.url}
            for href in page.eval_on_selector_all("a[href]", "els => els.map(e => e.href)"):
                if len(out["pages"]) >= max_pages:
                    break
                if urlparse(href).netloc != host or href in seen or "logout" in href.lower():
                    continue
                seen.add(href)
                try:
                    page.goto(href, wait_until="domcontentloaded")
                    _settle(page)
                    out["pages"].append(_snap(page, "linked page", limit))
                except Exception:
                    continue
            browser.close()
    except Exception as e:      # noqa: BLE001  (report, never crash the workflow)
        out["error"] = f"{type(e).__name__}: {str(e)[:300]}"
    print(json.dumps(out))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
