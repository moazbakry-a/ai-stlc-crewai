"""The ONE browser host of the application. Always runs in a SUBPROCESS: Playwright's sync objects are bound to the thread that
created them, while CrewAI runs flow methods and tools in worker threads, and a separate process also keeps the test-account
credentials (environment variables, never argv) away from the main process and the LLM.

Two modes, sharing the login, snapshot and read-only guard code:

* ``python -m ...discovery_worker``          one-shot discovery: JSON request on stdin -> one JSON line on stdout (ARIA snapshots
                                             of the landing page, the page after login and a few same-site links).
* ``python -m ...discovery_worker --serve``  persistent inspection session for the Automation Engineer's browser tools: first
                                             stdin line is the setup request, then one JSON command per line -> one JSON reply per line.

Read-only by construction: after the worker's own login, every request that is not GET/HEAD/OPTIONS is aborted at the network level,
navigation to other hosts is aborted, dialogs are dismissed, popups are closed, downloads are off. There is no typing/filling command.
Nothing ever returns input values, cookies or storage.
"""
from __future__ import annotations

import json
import os
import re
import sys
from urllib.parse import urljoin, urlparse

SAFE_METHODS = ("GET", "HEAD", "OPTIONS")
CLICKABLE_ROLES = ("tab", "menuitem", "menuitemradio", "menuitemcheckbox", "link", "treeitem", "option", "button")
# words that must never be clicked during inspection, even though the network guard would block a write anyway
DENY_WORDS = re.compile(r"(?i)\b(delete|remove|destroy|erase|purge|archive|log ?out|sign ?out|logoff|deactivate|disable|revoke|reset|"
                        r"save|submit|send|create|add|new|update|apply|confirm|pay|buy|order|checkout|upload|import|export|download|"
                        r"share|invite|transfer|approve|reject|publish|merge|close account)\b")
DENY_HREF = re.compile(r"(?i)(log-?out|sign-?out|logoff|delete|remove|destroy|download|export)")
ELEMENT_FIELDS = """(el) => {
  const a = (n) => el.getAttribute(n);
  const r = el.getBoundingClientRect();
  return {tag: el.tagName.toLowerCase(), role: a('role'), id: el.id || null, name_attr: a('name'), type: a('type'),
          placeholder: a('placeholder'), aria_label: a('aria-label'), title: a('title'), data_testid: a('data-testid'),
          href: el.tagName === 'A' ? a('href') : null, aria_expanded: a('aria-expanded'), aria_selected: a('aria-selected'),
          aria_haspopup: a('aria-haspopup'), disabled: el.disabled === true || a('aria-disabled') === 'true',
          visible: !!(r.width || r.height) && getComputedStyle(el).visibility !== 'hidden',
          text: (el.tagName === 'INPUT' || el.tagName === 'TEXTAREA' || el.tagName === 'SELECT') ? null : (el.innerText || '').trim().slice(0, 120)};
}"""


# ------------------------------------------------------------------------------------------------ shared browser code
def _settle(page) -> None:
    try:
        page.wait_for_load_state("networkidle", timeout=8000)
    except Exception:
        pass


def _aria(page_or_locator) -> str:
    target = page_or_locator.locator("body") if hasattr(page_or_locator, "goto") else page_or_locator
    try:
        return target.aria_snapshot()
    except Exception:
        try:
            return target.inner_text()
        except Exception:
            return ""


def _snap(page, label: str, limit: int) -> dict:
    return {"label": label, "url": page.url, "title": page.title(), "snapshot": _aria(page)[:limit]}


LOGIN_FAILED = ("the test account could not log in: the login form is still shown after submitting it. "
                "Check STLC_TEST_USERNAME / STLC_TEST_PASSWORD in .env (try them in a normal browser).")


class _Guard:
    """Network-level read-only + same-domain guard, installed AFTER the worker's own login."""

    def __init__(self, hosts: set[str]):
        self.hosts, self.blocked = hosts, []

    def __call__(self, route) -> None:
        req = route.request
        host = urlparse(req.url).hostname or ""
        if req.method.upper() not in SAFE_METHODS:
            self.blocked.append(f"{req.method} {urlparse(req.url).path}")
            route.abort()
        elif req.is_navigation_request() and req.url.startswith(("http:", "https:")) and host not in self.hosts:
            self.blocked.append(f"navigation to {host}")
            route.abort()
        else:
            route.continue_()


def open_browser(p, base: str, hosts: set[str], user: str, pw: str):
    """-> (browser, context, page, guard, pages_seen, login). Logs in (the only moment writes are possible), then locks the session down.
    login: "ok" | "failed" (the login form is still shown afterwards) | "no-credentials" | "no-login-form"."""
    browser = p.chromium.launch()
    context = browser.new_context(accept_downloads=False, viewport={"width": 1366, "height": 900}, service_workers="block")
    page = context.new_page()
    page.set_default_timeout(10000)
    page.on("dialog", lambda d: d.dismiss())
    pages = []
    page.goto(base, wait_until="domcontentloaded")
    _settle(page)
    pages.append(("landing page", page.url))
    pwd = page.locator("input[type=password]")
    login = "no-credentials" if not (user and pw) else "no-login-form" if not pwd.count() else ""
    if pwd.count():                             # the login form as the browser shows it BEFORE logging in (for tests of the login form)
        try:
            login_form_snapshot = _aria(page)
        except Exception:
            login_form_snapshot = ""
        pages.append(("login page (before login) - authenticated tests use the logged_in_page fixture instead", page.url, login_form_snapshot))
    if not login:
        field = page.locator("input:not([type=password]):not([type=hidden]):not([type=checkbox]):not([type=radio])").first
        field.fill(user)
        pwd.first.fill(pw)
        pwd.first.press("Enter")
        try:                                    # single-page apps log in with an async request: wait for the form to go away
            pwd.first.wait_for(state="hidden", timeout=15000)
        except Exception:
            pass
        _settle(page)
        login = "failed" if pwd.count() and pwd.first.is_visible() else "ok"
        pages.append(("after login with the test account" if login == "ok" else "login FAILED - still on the login form", page.url))
    guard = _Guard(hosts)
    context.route("**/*", guard)
    context.on("page", lambda extra: extra.close() if extra != page else None)     # no popups / new windows
    return browser, context, page, guard, pages, login


# ------------------------------------------------------------------------------------------------ one-shot discovery
def discover(req: dict) -> dict:
    base, max_pages, limit = req["base_url"], int(req.get("max_pages", 6)), int(req.get("limit", 3500))
    hosts = set(req.get("hosts") or [urlparse(base).hostname or ""])
    out: dict = {"pages": [], "error": ""}
    try:
        from playwright.sync_api import sync_playwright
        with sync_playwright() as p:
            browser, _ctx, page, _guard, seen_pages, login = open_browser(p, base, hosts, os.environ.get("STLC_DISC_USER", ""),
                                                                          os.environ.get("STLC_DISC_PASS", ""))
            if login == "failed":
                out["error"] = LOGIN_FAILED
            for label, url, *snap in seen_pages:
                if snap and snap[0]:
                    out["pages"].append({"label": label, "url": url, "title": "", "snapshot": snap[0][:limit]})
            out["pages"].append(_snap(page, seen_pages[-1][0], limit))
            host, seen = urlparse(base).netloc, {page.url}
            for href in page.eval_on_selector_all("a[href]", "els => els.map(e => e.href)"):
                if len(out["pages"]) >= max_pages:
                    break
                if urlparse(href).netloc != host or href in seen or DENY_HREF.search(href):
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
    return out


# ------------------------------------------------------------------------------------------------ persistent session
class Session:
    """Commands of the interactive inspection session. Every reply is a JSON-serialisable dict; errors are {'error': ...}."""

    def __init__(self, page, guard: _Guard, base: str, hosts: set[str], evidence_dir: str, limit: int):
        self.page, self.guard, self.base, self.hosts, self.evidence_dir, self.limit = page, guard, base, hosts, evidence_dir, limit
        self.shots = 0

    # -- helpers
    def _state(self, with_snapshot: bool = True) -> dict:
        out = {"url": self.page.url, "title": self.page.title()}
        if with_snapshot:
            out["snapshot"] = _aria(self.page)[: self.limit]
        if self.guard.blocked:
            out["blocked_requests"] = self.guard.blocked[-5:]
            self.guard.blocked.clear()
        return out

    def _locator(self, by: str, value: str, name: str | None = None, exact: bool = False):
        p = self.page
        if by == "role":
            return p.get_by_role(value, name=name, exact=exact) if name else p.get_by_role(value)
        if by == "label":
            return p.get_by_label(value, exact=exact)
        if by == "placeholder":
            return p.get_by_placeholder(value, exact=exact)
        if by == "text":
            return p.get_by_text(value, exact=exact)
        if by == "test_id":
            return p.get_by_test_id(value)
        if by == "css":
            return p.locator(value)
        raise ValueError(f"unknown locator kind {by!r}")

    # -- commands
    def navigate(self, path: str) -> dict:
        url = urljoin(self.base.rstrip("/") + "/", path.lstrip("/")) if not path.startswith(("http:", "https:")) else path
        if (urlparse(url).hostname or "") not in self.hosts:
            return {"error": f"refused: {urlparse(url).hostname} is not the configured application domain"}
        if DENY_HREF.search(urlparse(url).path):
            return {"error": "refused: this URL looks like a logout/delete/download action"}
        self.page.goto(url, wait_until="domcontentloaded")
        _settle(self.page)
        return self._state()

    def snapshot(self, by: str = "", value: str = "", name: str | None = None) -> dict:
        if by:
            loc = self._locator(by, value, name).first
            return {"url": self.page.url, "snapshot": _aria(loc)[: self.limit]}
        return self._state()

    def find(self, by: str, value: str, name: str | None = None, exact: bool = False, max_items: int = 5) -> dict:
        loc = self._locator(by, value, name, exact)
        count = loc.count()
        items = [loc.nth(i).evaluate(ELEMENT_FIELDS) for i in range(min(count, max_items))]
        return {"url": self.page.url, "count": count, "unique": count == 1, "elements": items}

    def navigation(self) -> dict:
        found = []
        for role in ("navigation", "tablist", "menubar", "menu"):
            for i in range(min(self.page.get_by_role(role).count(), 5)):
                found.append({"container": role, "outline": _aria(self.page.get_by_role(role).nth(i))[:1500]})
        toggles = self.page.locator("[aria-haspopup], [aria-expanded]")
        toggle_list = [toggles.nth(i).evaluate(ELEMENT_FIELDS) for i in range(min(toggles.count(), 15))]
        links = []
        for href, text in self.page.eval_on_selector_all("a[href]", "els => els.map(e => [e.href, (e.innerText||e.getAttribute('aria-label')||'').trim().slice(0,80)])"):
            if (urlparse(href).hostname or "") in self.hosts and not DENY_HREF.search(href):
                links.append({"text": text, "path": urlparse(href).path + (("#" + urlparse(href).fragment) if urlparse(href).fragment else "")})
        uniq = list({(x["text"], x["path"]): x for x in links}.values())[:40]
        return {"url": self.page.url, "regions": found, "toggles": toggle_list, "links": uniq}

    def open(self, role: str, name: str, exact: bool = False) -> dict:
        """Reveal another UI state by activating a tab, menu (toggle) or same-domain link. Never anything that looks like a change."""
        if role not in CLICKABLE_ROLES:
            return {"error": f"refused: only {', '.join(CLICKABLE_ROLES)} can be opened"}
        if DENY_WORDS.search(name):
            return {"error": f"refused: '{name}' looks like an action that changes data or the session"}
        loc = self.page.get_by_role(role, name=name, exact=exact)
        n = loc.count()
        if n != 1:
            return {"error": f"refused: {n} elements match role={role} name={name!r}; make it unique (exact=True or a more specific name)"}
        el = loc.first
        info = el.evaluate(ELEMENT_FIELDS)
        if el.evaluate("e => !!e.closest('form')") and info["tag"] in ("button", "input") and (info["type"] or "submit") == "submit":
            return {"error": "refused: this is a form submit button"}
        if role == "button" and not (info["aria_haspopup"] or info["aria_expanded"] is not None):
            return {"error": "refused: a plain button may perform an action; only menu/disclosure toggles (aria-haspopup / aria-expanded) can be opened"}
        if role == "link" and info["href"]:
            target = urljoin(self.page.url, info["href"])
            if (urlparse(target).hostname or "") not in self.hosts or DENY_HREF.search(target):
                return {"error": "refused: the link leaves the application domain or looks like a logout/delete/download"}
        el.click()
        _settle(self.page)
        return self._state()

    def screenshot(self, label: str = "page") -> dict:
        if not self.evidence_dir:
            return {"error": "no evidence folder"}
        os.makedirs(self.evidence_dir, exist_ok=True)
        self.shots += 1
        path = os.path.join(self.evidence_dir, f"{self.shots:02d}-{re.sub(r'[^a-z0-9]+', '-', label.lower()).strip('-')[:40] or 'page'}.png")
        self.page.screenshot(path=path, full_page=False, mask=[self.page.locator("input[type=password]")])
        return {"url": self.page.url, "title": self.page.title(), "saved": path}


def serve() -> int:
    """Line protocol: setup JSON first, then {"cmd": ..., "args": {...}} per line -> one JSON reply per line. 'close' ends it."""
    def reply(obj) -> None:
        sys.stdout.write(json.dumps(obj, default=str) + "\n")
        sys.stdout.flush()

    setup = json.loads(sys.stdin.readline() or "{}")
    base = setup["base_url"]
    hosts = set(setup.get("hosts") or [urlparse(base).hostname or ""])
    try:
        from playwright.sync_api import sync_playwright
        p = sync_playwright().start()
        browser, _ctx, page, guard, seen, login = open_browser(p, base, hosts, os.environ.get("STLC_DISC_USER", ""),
                                                               os.environ.get("STLC_DISC_PASS", ""))
    except Exception as e:      # noqa: BLE001
        reply({"ready": False, "error": f"{type(e).__name__}: {str(e)[:300]}"})
        return 1
    session = Session(page, guard, base, hosts, setup.get("evidence_dir", ""), int(setup.get("limit", 4000)))
    reply({"ready": True, "login": login, "logged_in": login == "ok", **session._state(with_snapshot=False)})
    commands = {"navigate": session.navigate, "snapshot": session.snapshot, "find": session.find, "navigation": session.navigation,
                "open": session.open, "screenshot": session.screenshot}
    for line in sys.stdin:
        if not line.strip():
            continue
        try:
            msg = json.loads(line)
            if msg.get("cmd") == "close":
                break
            fn = commands.get(msg.get("cmd"))
            reply(fn(**(msg.get("args") or {})) if fn else {"error": f"unknown command {msg.get('cmd')!r}"})
        except Exception as e:      # noqa: BLE001  (one bad command must not end the session)
            reply({"error": f"{type(e).__name__}: {str(e).splitlines()[0][:300] if str(e) else ''}"})
    try:
        browser.close()
        p.stop()
    except Exception:
        pass
    return 0


def main() -> int:
    if "--serve" in sys.argv[1:]:
        return serve()
    print(json.dumps(discover(json.loads(sys.stdin.read() or "{}"))))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
