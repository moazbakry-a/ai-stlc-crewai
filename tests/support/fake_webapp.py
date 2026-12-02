"""Tiny local web application for the browser-inspection tests. Records every request so tests can prove the session is read-only."""
from __future__ import annotations

import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs

LOGIN = """<!doctype html><html><head><title>Login</title></head><body>
<h1>Sign in</h1>
<form method="post" action="/login"><label>Username <input name="u"></label><label>Password <input name="p" type="password"></label>
<button type="submit">Login</button></form></body></html>"""

APP = """<!doctype html><html><head><title>Dashboard</title></head><body>
<nav aria-label="Main"><a href="/app">Home</a> <a href="/projects">Projects</a> <a href="/logout">Logout</a> <a href="http://example.org/">Docs</a></nav>
<main>
<h1>Dashboard</h1>
<p>Signed in as {user}</p>
<label>Search <input id="search" value="secret-value-xyz"></label>
<div role="tablist">
  <button role="tab" aria-selected="true" onclick="show('overview')">Overview</button>
  <button role="tab" aria-selected="false" onclick="show('settings')">Settings</button>
  <button role="tab" aria-selected="false" onclick="fetch('/api/track',{{method:'POST'}}).catch(()=>{{}});show('stats')">Stats</button>
</div>
<section id="overview" role="tabpanel">Overview panel</section>
<section id="settings" role="tabpanel" hidden>Notification preferences panel</section>
<section id="stats" role="tabpanel" hidden>Stats panel</section>
<button aria-haspopup="menu" aria-expanded="false" onclick="document.getElementById('m').hidden=false;this.setAttribute('aria-expanded','true')">Actions</button>
<ul id="m" role="menu" hidden><li role="menuitem">Rename</li><li role="menuitem">Delete</li></ul>
<button data-testid="danger" onclick="fetch('/api/delete',{{method:'POST'}})">Delete project</button>
<button onclick="fetch('/api/thing',{{method:'DELETE'}})">Refresh</button>
</main>
<script>function show(id){{for(const s of document.querySelectorAll('[role=tabpanel]'))s.hidden=s.id!==id;}}</script>
</body></html>"""

PROJECTS = """<!doctype html><html><head><title>Projects</title></head><body><h1>Projects</h1>
<form method="post" action="/projects"><label>Project name <input name="n" placeholder="New project name"></label><button type="submit">Create</button></form>
</body></html>"""


class FakeWebApp:
    def __init__(self, user: str = "alice@example.com", password: str | None = None, show_password_toggle: bool = False):
        self.requests: list[tuple[str, str]] = []
        self.user, self.password = user, password          # password=None accepts any password
        # like Vikunja: a "Show the password" button next to the field, so get_by_label("Password") matches TWO elements
        self.login_html = LOGIN.replace('type="password"></label>', 'type="password"> <button type="button" aria-label="Show the password">o</button></label>') \
            if show_password_toggle else LOGIN
        app = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def _send(self, code: int, body: str = "", headers: dict | None = None):
                data = body.encode()
                self.send_response(code)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(data)))
                for k, v in (headers or {}).items():
                    self.send_header(k, v)
                self.end_headers()
                self.wfile.write(data)

            def do_GET(self):
                app.requests.append(("GET", self.path))
                logged_in = "session=ok" in (self.headers.get("Cookie") or "")
                if self.path in ("/", "/login"):
                    return self._send(200, app.login_html) if not logged_in else self._send(303, headers={"Location": "/app"})
                if not logged_in:
                    return self._send(303, headers={"Location": "/"})
                pages = {"/app": APP.format(user=app.user), "/projects": PROJECTS, "/logout": "<p>bye</p>"}
                return self._send(200, pages[self.path]) if self.path in pages else self._send(404, "<p>not found</p>")

            def _write(self):
                app.requests.append((self.command, self.path))
                length = int(self.headers.get("Content-Length") or 0)
                form = parse_qs(self.rfile.read(length).decode())
                if self.path == "/login" and app.password is not None and form.get("p", [""])[0] != app.password:
                    return self._send(200, app.login_html.replace("<h1>Sign in</h1>", "<h1>Sign in</h1><p role=alert>Wrong username or password.</p>"))
                if self.path == "/login":
                    return self._send(303, headers={"Location": "/app", "Set-Cookie": "session=ok; Path=/"})
                return self._send(200, "changed")

            do_POST = do_PUT = do_DELETE = do_PATCH = _write

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def writes(self) -> list[tuple[str, str]]:
        return [r for r in self.requests if r[0] != "GET"]

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()
