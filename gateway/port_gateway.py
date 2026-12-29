#!/usr/bin/env python3
"""Local Service Port Gateway Manager (Web UI with Cookie Auth, JSON API, and Nginx route renderer)."""

import base64
import hashlib
import hmac
import json
import os
import re
import socket
import subprocess
import sys
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

ROUTES_JSON = "/etc/port-gateway/routes.json"
ROUTES_INC = "/etc/nginx/conf.d/routes.inc"
NGINX_PID = "/run/nginx.pid"
HTPASSWD_FILE = "/run/gateway/htpasswd"
RUNTIME_ENV = "/run/secrets/runtime.env"

NAME_RE = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9._-]{0,47}$")
HOST_RE = re.compile(r"^[a-zA-Z0-9.-]{1,64}$")
RESERVED_NAMES = {"_novnc", "_kasm", "_proxy", "desk", "ws", "vnc.html", "vnc_lite.html", "websockify", "login", "logout"}
DISALLOWED_PORTS = {6080, 6081, 6082}

LOGIN_HTML = """<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>Port Gateway Login</title>
  <style>
    :root {
      --bg: #11111b;
      --surface: #1e1e2e;
      --border: #313244;
      --text: #cdd6f4;
      --muted: #a6adc8;
      --accent: #89b4fa;
      --red: #f38ba8;
    }
    * { box-sizing: border-box; }
    body {
      margin: 0;
      min-height: 100vh;
      display: flex;
      align-items: center;
      justify-content: center;
      padding: 16px;
      background: var(--bg);
      color: var(--text);
      font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif;
    }
    .card {
      width: 100%;
      max-width: 400px;
      background: var(--surface);
      border: 1px solid var(--border);
      border-radius: 14px;
      padding: 28px 24px;
    }
    h1 { margin: 0 0 6px 0; font-size: 1.35rem; }
    .sub { color: var(--muted); font-size: 0.9rem; margin-bottom: 20px; }
    label { display: block; font-size: 0.85rem; color: var(--muted); margin-bottom: 6px; }
    input[type="password"] {
      width: 100%;
      padding: 10px 12px;
      border-radius: 8px;
      border: 1px solid var(--border);
      background: var(--bg);
      color: var(--text);
      font-size: 1rem;
      margin-bottom: 14px;
    }
    input[type="password"]:focus { outline: none; border-color: var(--accent); }
    button {
      width: 100%;
      padding: 10px 14px;
      border: none;
      border-radius: 8px;
      background: var(--accent);
      color: #11111b;
      font-size: 0.95rem;
      font-weight: 600;
      cursor: pointer;
    }
    button:hover { opacity: 0.92; }
    .err { color: var(--red); font-size: 0.88rem; margin-top: 10px; min-height: 20px; }
    .back { display: block; text-align: center; margin-top: 14px; color: var(--muted); font-size: 0.85rem; text-decoration: none; }
    .back:hover { color: var(--accent); }
  </style>
</head>
<body>
  <div class="card">
    <h1>Port Gateway Login</h1>
    <div class="sub">أدخل كلمة مرور VNC الخاصة بالتطبيق للدخول إلى لوحة المسارات</div>
    <form onsubmit="doLogin(event)">
      <label for="pw">VNC Password / كلمة المرور</label>
      <input id="pw" type="password" placeholder="Enter VNC password" required autofocus>
      <button type="submit">Sign In / دخول</button>
      <div id="err" class="err"></div>
    </form>
    <a class="back" href="../">← Back to vdesk Desktop</a>
  </div>
  <script>
    async function doLogin(ev) {
      ev.preventDefault();
      const err = document.getElementById('err');
      err.textContent = '';
      const password = document.getElementById('pw').value;
      try {
        const res = await fetch('login', {
          method: 'POST',
          headers: {'Content-Type': 'application/json'},
          body: JSON.stringify({password})
        });
        const data = await res.json();
        if (!res.ok) {
          err.textContent = data.error || 'Invalid password';
          return;
        }
        window.location.reload();
      } catch (e) {
        err.textContent = 'Connection error: ' + e;
      }
    }
  </script>
</body>
</html>
"""

HTML_PAGE = """<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>Port Gateway — Local Service Router</title>
  <style>
    :root {
      --bg: #11111b;
      --surface: #1e1e2e;
      --surface-alt: #27273a;
      --border: #313244;
      --text: #cdd6f4;
      --muted: #a6adc8;
      --accent: #89b4fa;
      --green: #a6e3a1;
      --red: #f38ba8;
      --yellow: #f9e2af;
    }
    * { box-sizing: border-box; }
    body {
      margin: 0;
      padding: 24px 16px;
      background: var(--bg);
      color: var(--text);
      font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif;
    }
    .container { max-width: 960px; margin: 0 auto; }
    header {
      display: flex;
      justify-content: space-between;
      align-items: center;
      flex-wrap: wrap;
      gap: 12px;
      margin-bottom: 24px;
    }
    h1 { margin: 0; font-size: 1.5rem; }
    .subtitle { color: var(--muted); font-size: 0.9rem; margin-top: 4px; }
    .btn {
      display: inline-flex;
      align-items: center;
      gap: 6px;
      padding: 8px 14px;
      border-radius: 8px;
      border: 1px solid var(--border);
      background: var(--surface-alt);
      color: var(--text);
      font-size: 0.9rem;
      font-weight: 500;
      text-decoration: none;
      cursor: pointer;
    }
    .btn:hover { border-color: var(--accent); }
    .btn-primary { background: var(--accent); color: #11111b; border-color: var(--accent); font-weight: 600; }
    .btn-primary:hover { opacity: 0.92; }
    .btn-danger { color: var(--red); border-color: rgba(243,139,168,0.35); }
    .btn-danger:hover { border-color: var(--red); }
    .card {
      background: var(--surface);
      border: 1px solid var(--border);
      border-radius: 12px;
      padding: 20px;
      margin-bottom: 20px;
    }
    .card h2 { margin: 0 0 14px 0; font-size: 1.1rem; }
    .form-grid {
      display: grid;
      grid-template-columns: repeat(auto-fit, minmax(180px, 1fr));
      gap: 12px;
      align-items: end;
    }
    label { display: block; font-size: 0.85rem; color: var(--muted); margin-bottom: 6px; }
    input[type="text"], input[type="number"] {
      width: 100%;
      padding: 9px 12px;
      border-radius: 8px;
      border: 1px solid var(--border);
      background: var(--bg);
      color: var(--text);
      font-size: 0.95rem;
    }
    input:focus { outline: none; border-color: var(--accent); }
    .checks {
      display: flex;
      flex-wrap: wrap;
      gap: 18px;
      margin-top: 14px;
      align-items: center;
    }
    .check-label {
      display: inline-flex;
      align-items: center;
      gap: 8px;
      margin: 0;
      color: var(--text);
      cursor: pointer;
      font-size: 0.9rem;
    }
    table { width: 100%; border-collapse: collapse; }
    th, td { text-align: left; padding: 12px 10px; border-bottom: 1px solid var(--border); font-size: 0.92rem; }
    th { color: var(--muted); font-weight: 600; font-size: 0.82rem; text-transform: uppercase; letter-spacing: 0.04em; }
    .badge {
      display: inline-block;
      padding: 3px 9px;
      border-radius: 999px;
      font-size: 0.76rem;
      font-weight: 600;
    }
    .badge-on { background: rgba(166,227,161,0.16); color: var(--green); }
    .badge-off { background: rgba(166,173,200,0.14); color: var(--muted); }
    .badge-auth { background: rgba(249,226,175,0.15); color: var(--yellow); }
    .badge-pub { background: rgba(137,180,250,0.15); color: var(--accent); }
    .actions { display: flex; gap: 6px; flex-wrap: wrap; }
    .msg { margin-top: 12px; font-size: 0.9rem; min-height: 20px; }
    .msg.ok { color: var(--green); }
    .msg.err { color: var(--red); }
    code { background: var(--bg); padding: 2px 6px; border-radius: 5px; font-size: 0.88rem; }
  </style>
</head>
<body>
  <div class="container">
    <header>
      <div>
        <h1>Port Gateway — Local Service Router</h1>
        <div class="subtitle">انشر أي خدمة محلية (<code>127.0.0.1:PORT</code>) على رابط مباشر مثل <code>/&lt;name&gt;/</code></div>
      </div>
      <div style="display:flex;gap:8px;flex-wrap:wrap;">
        <a class="btn" href="../">vdesk Desktop</a>
        <button class="btn" onclick="loadRoutes()">Refresh</button>
        <button class="btn btn-danger" onclick="logout()">Logout</button>
      </div>
    </header>

    <section class="card">
      <h2>Add / Update Route (إضافة أو تعديل مسار)</h2>
      <form id="route-form" onsubmit="saveRoute(event)">
        <div class="form-grid">
          <div>
            <label for="name">Route Name / التسمية</label>
            <input id="name" type="text" placeholder="e.g. myapp" required>
          </div>
          <div>
            <label for="port">Local Port / البورت المحلي</label>
            <input id="port" type="number" placeholder="e.g. 3000" min="1" max="65535" required>
          </div>
          <div>
            <button type="submit" class="btn btn-primary" style="width:100%;justify-content:center;">Publish Route</button>
          </div>
        </div>
        <div class="checks">
          <label class="check-label"><input id="strip_prefix" type="checkbox" checked> Strip Prefix (إزالة التسمية عند التوجيه للمخدم المحلي)</label>
          <label class="check-label"><input id="auth" type="checkbox"> Password Protect (حماية بكلمة مرور VNC)</label>
        </div>
        <div id="msg" class="msg"></div>
      </form>
    </section>

    <section class="card">
      <h2>Active Routes (المسارات النشطة)</h2>
      <div style="overflow-x:auto;">
        <table>
          <thead>
            <tr>
              <th>Path / الرابط</th>
              <th>Target / الهدف</th>
              <th>Port Status</th>
              <th>Access</th>
              <th>Actions</th>
            </tr>
          </thead>
          <tbody id="routes-body">
            <tr><td colspan="5" style="color:var(--muted);">Loading...</td></tr>
          </tbody>
        </table>
      </div>
    </section>
  </div>

  <script>
    function showMsg(text, isErr) {
      const el = document.getElementById('msg');
      el.textContent = text;
      el.className = 'msg ' + (isErr ? 'err' : 'ok');
    }

    async function loadRoutes() {
      try {
        const res = await fetch('api/routes');
        if (res.status === 401) { window.location.reload(); return; }
        const data = await res.json();
        const body = document.getElementById('routes-body');
        if (!data.routes || data.routes.length === 0) {
          body.innerHTML = '<tr><td colspan="5" style="color:var(--muted);">No custom routes yet. Add one above or run <code>route add myapp 3000</code> in terminal.</td></tr>';
          return;
        }
        body.innerHTML = data.routes.map(r => {
          const urlPath = '../' + encodeURIComponent(r.name) + '/';
          const fullUrl = window.location.origin + '/' + encodeURIComponent(r.name) + '/';
          const statusBadge = !r.enabled
            ? '<span class="badge badge-off">PAUSED</span>'
            : (r.online ? '<span class="badge badge-on">ONLINE</span>' : '<span class="badge badge-off">OFFLINE</span>');
          const authBadge = r.auth
            ? '<span class="badge badge-auth">Protected</span>'
            : '<span class="badge badge-pub">Public</span>';
          const toggleLabel = r.enabled ? 'Pause' : 'Enable';
          return `<tr>
            <td><a href="${urlPath}" target="_blank" style="color:var(--accent);text-decoration:none;font-weight:600;">/${r.name}/</a></td>
            <td><code>${r.host}:${r.port}</code> ${r.strip_prefix ? '' : '<span style="color:var(--muted);font-size:0.78rem;">(keep-prefix)</span>'}</td>
            <td>${statusBadge}</td>
            <td>${authBadge}</td>
            <td>
              <div class="actions">
                <a class="btn" href="${urlPath}" target="_blank">Open</a>
                <button class="btn" onclick="copyUrl('${fullUrl}')">Copy</button>
                <button class="btn" onclick="toggleRoute('${r.name}')">${toggleLabel}</button>
                <button class="btn btn-danger" onclick="deleteRoute('${r.name}')">Delete</button>
              </div>
            </td>
          </tr>`;
        }).join('');
      } catch (e) {
        showMsg('Failed to load routes: ' + e, true);
      }
    }

    async function saveRoute(ev) {
      ev.preventDefault();
      const payload = {
        name: document.getElementById('name').value.trim(),
        port: parseInt(document.getElementById('port').value, 10),
        strip_prefix: document.getElementById('strip_prefix').checked,
        auth: document.getElementById('auth').checked,
        enabled: true
      };
      try {
        const res = await fetch('api/routes', {
          method: 'POST',
          headers: {'Content-Type': 'application/json'},
          body: JSON.stringify(payload)
        });
        if (res.status === 401) { window.location.reload(); return; }
        const data = await res.json();
        if (!res.ok) {
          showMsg(data.error || 'Error saving route', true);
          return;
        }
        showMsg('Saved & reloaded: /' + payload.name + '/ -> 127.0.0.1:' + payload.port, false);
        document.getElementById('route-form').reset();
        document.getElementById('strip_prefix').checked = true;
        loadRoutes();
      } catch (e) {
        showMsg('Request failed: ' + e, true);
      }
    }

    async function toggleRoute(name) {
      await fetch('api/routes/' + encodeURIComponent(name) + '/toggle', {method: 'POST'});
      loadRoutes();
    }

    async function deleteRoute(name) {
      await fetch('api/routes/' + encodeURIComponent(name), {method: 'DELETE'});
      showMsg('Removed route /' + name + '/', false);
      loadRoutes();
    }

    async function logout() {
      await fetch('logout', {method: 'POST'});
      window.location.reload();
    }

    function copyUrl(url) {
      navigator.clipboard.writeText(url).then(() => showMsg('Copied: ' + url, false));
    }

    loadRoutes();
    setInterval(loadRoutes, 5000);
  </script>
</body>
</html>
"""


def load_admin_sha_hash():
    if not os.path.exists(HTPASSWD_FILE):
        return ""
    with open(HTPASSWD_FILE, "r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if line.startswith("admin:"):
                return line.split(":", 1)[1]
    return ""


def verify_password(password):
    expected = load_admin_sha_hash()
    if not expected:
        return False
    digest = "{SHA}" + base64.b64encode(hashlib.sha1(password.encode("utf-8")).digest()).decode("ascii")
    return hmac.compare_digest(digest, expected)


def get_session_secret():
    return hashlib.sha256(("pg-session:" + load_admin_sha_hash()).encode("utf-8")).digest()


def make_session_token():
    msg = b"admin:v1"
    sig = hmac.new(get_session_secret(), msg, hashlib.sha256).hexdigest()
    return f"admin.v1.{sig}"


def verify_session_token(token):
    if not token:
        return False
    expected = make_session_token()
    return hmac.compare_digest(token, expected)


def is_authenticated(headers):
    if headers.get("X-Gateway-Proxied") != "1":
        return True

    cookie_hdr = headers.get("Cookie", "")
    if cookie_hdr:
        c = SimpleCookie()
        try:
            c.load(cookie_hdr)
        except Exception:
            pass
        if "pg_session" in c and verify_session_token(c["pg_session"].value):
            return True

    auth_hdr = headers.get("Authorization", "")
    if auth_hdr.startswith("Basic "):
        try:
            decoded = base64.b64decode(auth_hdr[6:].strip()).decode("utf-8")
            _, pw = decoded.split(":", 1)
            if verify_password(pw):
                return True
        except Exception:
            pass
    return False


def load_extra_routes_env():
    if not os.path.exists(RUNTIME_ENV):
        return ""
    with open(RUNTIME_ENV, "r", encoding="utf-8") as f:
        for line in f:
            if line.startswith("EXTRA_ROUTES="):
                return line.split("=", 1)[1].strip().strip("'").strip('"')
    return os.environ.get("EXTRA_ROUTES", "")


def validate_route(item):
    if not isinstance(item, dict):
        raise ValueError("Route must be an object")
    name = str(item.get("name", "")).strip()
    if not NAME_RE.match(name) or name in RESERVED_NAMES:
        raise ValueError(f"Invalid or reserved route name: '{name}'")
    try:
        port = int(item.get("port"))
    except (TypeError, ValueError) as exc:
        raise ValueError("Port must be an integer") from exc
    if port < 1 or port > 65535 or port in DISALLOWED_PORTS:
        raise ValueError(f"Invalid or reserved port: {port}")
    host = str(item.get("host", "127.0.0.1")).strip() or "127.0.0.1"
    if not HOST_RE.match(host):
        raise ValueError(f"Invalid host: {host}")
    return {
        "name": name,
        "port": port,
        "host": host,
        "strip_prefix": bool(item.get("strip_prefix", True)),
        "auth": bool(item.get("auth", False)),
        "enabled": bool(item.get("enabled", True)),
    }


def load_routes():
    os.makedirs(os.path.dirname(ROUTES_JSON), exist_ok=True)
    routes = []
    if os.path.exists(ROUTES_JSON):
        with open(ROUTES_JSON, "r", encoding="utf-8") as f:
            raw = json.load(f)
            if isinstance(raw, list):
                routes = raw

    extra_raw = load_extra_routes_env()
    if extra_raw:
        existing_names = {r.get("name") for r in routes}
        added = False
        for token in extra_raw.split(","):
            token = token.strip()
            if ":" not in token:
                continue
            rname, rport = token.split(":", 1)
            rname = rname.strip()
            if rname and rname not in existing_names:
                try:
                    routes.append(validate_route({"name": rname, "port": int(rport.strip())}))
                    existing_names.add(rname)
                    added = True
                except ValueError:
                    pass
        if added:
            save_routes(routes)
    return routes


def save_routes(routes):
    os.makedirs(os.path.dirname(ROUTES_JSON), exist_ok=True)
    tmp = ROUTES_JSON + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(routes, f, indent=2)
    os.replace(tmp, ROUTES_JSON)


def build_routes_inc(routes):
    lines = ["# Auto-generated by port_gateway.py"]
    for r in routes:
        if not r.get("enabled", True):
            continue
        name = r["name"]
        host = r.get("host", "127.0.0.1")
        port = r["port"]
        strip = r.get("strip_prefix", True)
        auth = r.get("auth", False)

        proxy_target = f"http://{host}:{port}/" if strip else f"http://{host}:{port}"
        lines.append(f"location = /{name} {{ return 302 /{name}/; }}")
        lines.append(f"location /{name}/ {{")
        if auth:
            lines.append(f'    auth_basic "Protected Service ({name})";')
            lines.append(f"    auth_basic_user_file {HTPASSWD_FILE};")
        lines.append(f"    proxy_pass {proxy_target};")
        lines.append("    proxy_http_version 1.1;")
        lines.append("    proxy_set_header Upgrade $http_upgrade;")
        lines.append("    proxy_set_header Connection $connection_upgrade;")
        lines.append("    proxy_set_header Host $host;")
        lines.append("    proxy_set_header X-Real-IP $remote_addr;")
        lines.append("    proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;")
        lines.append("    proxy_set_header X-Forwarded-Proto https;")
        lines.append(f"    proxy_set_header X-Forwarded-Prefix /{name};")
        lines.append("    proxy_read_timeout 86400s;")
        lines.append("    proxy_send_timeout 86400s;")
        lines.append("    proxy_buffering off;")
        lines.append("}")
    return "\n".join(lines) + "\n"


def is_nginx_running():
    if not os.path.exists(NGINX_PID):
        return False
    try:
        with open(NGINX_PID, "r", encoding="utf-8") as f:
            pid = int(f.read().strip())
        os.kill(pid, 0)
        return True
    except (OSError, ValueError):
        return False


def render_and_reload(routes, reload_nginx=True):
    os.makedirs(os.path.dirname(ROUTES_INC), exist_ok=True)
    prev = None
    if os.path.exists(ROUTES_INC):
        with open(ROUTES_INC, "r", encoding="utf-8") as f:
            prev = f.read()

    new_conf = build_routes_inc(routes)
    tmp = ROUTES_INC + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(new_conf)
    os.replace(tmp, ROUTES_INC)

    if reload_nginx and os.path.exists("/etc/nginx/nginx.conf"):
        res = subprocess.run(["/usr/sbin/nginx", "-t"], capture_output=True, text=True)
        if res.returncode != 0:
            if prev is not None:
                with open(ROUTES_INC, "w", encoding="utf-8") as f:
                    f.write(prev)
            raise RuntimeError(res.stderr.strip() or "nginx -t failed")
        if is_nginx_running():
            rel = subprocess.run(["/usr/sbin/nginx", "-s", "reload"], capture_output=True, text=True)
            if rel.returncode != 0:
                raise RuntimeError(rel.stderr.strip() or "nginx -s reload failed")


def check_port_online(host, port):
    try:
        with socket.create_connection((host, int(port)), timeout=0.25):
            return True
    except OSError:
        return False


class GatewayHandler(BaseHTTPRequestHandler):
    def log_message(self, format, *args):
        return

    def _send_json(self, code, obj, extra_headers=None):
        body = json.dumps(obj).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        if extra_headers:
            for k, v in extra_headers.items():
                self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def _send_html(self, code, html):
        body = html.encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _read_body_dict(self):
        length = int(self.headers.get("Content-Length", "0"))
        if length <= 0 or length > 65536:
            return {}
        raw = self.rfile.read(length).decode("utf-8")
        ctype = self.headers.get("Content-Type", "")
        if "application/x-www-form-urlencoded" in ctype:
            qs = parse_qs(raw)
            return {k: v[0] for k, v in qs.items() if v}
        return json.loads(raw)

    def do_GET(self):
        path = urlparse(self.path).path
        if path == "/" or path == "/index.html":
            if not is_authenticated(self.headers):
                self._send_html(200, LOGIN_HTML)
            else:
                self._send_html(200, HTML_PAGE)
            return

        if not is_authenticated(self.headers):
            self._send_json(401, {"error": "Unauthorized"})
            return

        if path == "/api/routes":
            routes = load_routes()
            enriched = []
            for r in routes:
                item = dict(r)
                item["online"] = check_port_online(r.get("host", "127.0.0.1"), r["port"])
                enriched.append(item)
            self._send_json(200, {"routes": enriched})
            return

        self._send_json(404, {"error": "Not found"})

    def do_POST(self):
        path = urlparse(self.path).path
        if path == "/login":
            try:
                data = self._read_body_dict()
                pw = str(data.get("password", ""))
            except Exception:
                self._send_json(400, {"error": "Invalid request"})
                return
            if verify_password(pw):
                tok = make_session_token()
                self._send_json(
                    200,
                    {"ok": True},
                    {"Set-Cookie": f"pg_session={tok}; Path=/_proxy/; HttpOnly; SameSite=Lax; Max-Age=604800"},
                )
            else:
                self._send_json(401, {"error": "Invalid password / كلمة المرور غير صحيحة"})
            return

        if path == "/logout":
            self._send_json(
                200,
                {"ok": True},
                {"Set-Cookie": "pg_session=; Path=/_proxy/; HttpOnly; SameSite=Lax; Max-Age=0"},
            )
            return

        if not is_authenticated(self.headers):
            self._send_json(401, {"error": "Unauthorized"})
            return

        if path == "/api/routes":
            try:
                data = self._read_body_dict()
                route = validate_route(data)
                routes = load_routes()
                routes = [r for r in routes if r["name"] != route["name"]]
                routes.append(route)
                render_and_reload(routes, reload_nginx=True)
                save_routes(routes)
                self._send_json(200, {"ok": True, "route": route})
            except (ValueError, RuntimeError, json.JSONDecodeError) as exc:
                self._send_json(400, {"error": str(exc)})
            return

        if path.startswith("/api/routes/") and path.endswith("/toggle"):
            name = path[len("/api/routes/"):-len("/toggle")].strip("/")
            routes = load_routes()
            found = False
            for r in routes:
                if r["name"] == name:
                    r["enabled"] = not r.get("enabled", True)
                    found = True
                    break
            if not found:
                self._send_json(404, {"error": "Route not found"})
                return
            try:
                render_and_reload(routes, reload_nginx=True)
                save_routes(routes)
                self._send_json(200, {"ok": True})
            except RuntimeError as exc:
                self._send_json(500, {"error": str(exc)})
            return

        if path == "/api/reload":
            try:
                routes = load_routes()
                render_and_reload(routes, reload_nginx=True)
                self._send_json(200, {"ok": True})
            except RuntimeError as exc:
                self._send_json(500, {"error": str(exc)})
            return

        self._send_json(404, {"error": "Not found"})

    def do_DELETE(self):
        if not is_authenticated(self.headers):
            self._send_json(401, {"error": "Unauthorized"})
            return

        path = urlparse(self.path).path
        if path.startswith("/api/routes/"):
            name = path[len("/api/routes/"):].strip("/")
            routes = load_routes()
            new_routes = [r for r in routes if r["name"] != name]
            if len(new_routes) == len(routes):
                self._send_json(404, {"error": "Route not found"})
                return
            try:
                render_and_reload(new_routes, reload_nginx=True)
                save_routes(new_routes)
                self._send_json(200, {"ok": True})
            except RuntimeError as exc:
                self._send_json(500, {"error": str(exc)})
            return

        self._send_json(404, {"error": "Not found"})


def main():
    cmd = sys.argv[1] if len(sys.argv) > 1 else "serve"
    if cmd == "render":
        routes = load_routes()
        render_and_reload(routes, reload_nginx=False)
        return
    if cmd == "serve":
        routes = load_routes()
        render_and_reload(routes, reload_nginx=False)
        server = ThreadingHTTPServer(("127.0.0.1", 6082), GatewayHandler)
        print("[port-gateway] Listening on 127.0.0.1:6082", flush=True)
        server.serve_forever()
    else:
        print(f"Unknown command: {cmd}", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
