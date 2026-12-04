"""HTTPS and a password login for the trial sender.

- HTTPS: a certificate you supply (`--cert`, `--key`), or else a self-signed one made on first start and kept in the
  config directory. Browsers warn about a self-signed certificate; a real one (for example from `tailscale cert` or
  Let's Encrypt) does not.
- Login: one password, stored only as a scrypt hash in `<config>/auth.json`. Set it with
  `python3 sender_ws.py --set-password` (it asks twice, or reads one line from stdin). A correct password gives a
  session cookie (HttpOnly, Secure, SameSite=Strict) that the page and its WebSocket need.
- The WebSocket also checks that the page asking for it came from this server (Origin header), so another site
  cannot open the stream in your browser.
- Failed logins are slowed down and limited per address, one attempt checked at a time.
- Setting a new password signs every browser out, and an open stream closes within a few seconds of its sign-in
  ending (a new password, signing out, expiry), without a restart.
"""
import asyncio
import base64
import getpass
import hashlib
import hmac
import json
import os
import pathlib
import secrets
import socket
import ssl
import subprocess
import sys
import time

from aiohttp import web

COOKIE = "heliostat_session"
SESSION_SECONDS = 12 * 3600
FAILED_LOGIN_LIMIT = 5          # per address, per window
FAILED_LOGIN_TOTAL = 30         # all addresses together, per window (one user, so this is generous)
FAILED_LOGIN_WINDOW = 300       # seconds
SCRYPT = {"n": 2 ** 15, "r": 8, "p": 1}

# Scripts: our own files and the page's inline module by its hash (install(inline_scripts=...)), not any inline
# script, so text that ever got into the page as markup could not run.
CSP = ("default-src 'self'; script-src 'self'{hashes}; "
       "style-src 'self' 'unsafe-inline'; connect-src 'self'; img-src 'self' data:; "
       "frame-ancestors 'none'; base-uri 'none'; form-action 'self'")
SECURITY_HEADERS = {
    "Content-Security-Policy": CSP.format(hashes=""),
    "Referrer-Policy": "no-referrer",
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Cache-Control": "no-store",
}


def default_config_dir():
    return pathlib.Path(os.environ.get("XDG_CONFIG_HOME", pathlib.Path.home() / ".config")) / "heliostat"


# Password

def _hash(password, salt):
    return hashlib.scrypt(password.encode(), salt=salt, maxmem=128 * 1024 * 1024, dklen=32, **SCRYPT)


def set_password(config_dir):
    """Ask for a new password (twice on a terminal, one line from stdin otherwise) and store its hash."""
    if sys.stdin.isatty():
        first = getpass.getpass("New Heliostat password: ")
        if first != getpass.getpass("Same again: "):
            raise SystemExit("The two passwords differ; nothing was changed.")
    else:
        first = sys.stdin.readline().rstrip("\n")
    if len(first) < 12:
        raise SystemExit("Use at least 12 characters; nothing was changed.")
    salt = secrets.token_bytes(16)
    config_dir.mkdir(parents=True, exist_ok=True)
    path = config_dir / "auth.json"
    tmp = path.with_suffix(".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        json.dump({"scrypt": SCRYPT, "salt": salt.hex(), "hash": _hash(first, salt).hex()}, f)
    os.replace(tmp, path)
    # A new password ends every sign-in: someone who had the old one (or a stolen cookie) is out too. A running
    # sender sees both files change and closes their streams (Auth.refresh).
    _write_private(config_dir / "sessions.json", {})
    print(f"Password set. Its hash is in {path}. Every browser that was signed in has to sign in again.")


def _write_private(path, data):
    tmp = path.with_suffix(".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        json.dump(data, f)
    os.replace(tmp, path)


def _mtime(path):
    try:
        return path.stat().st_mtime_ns
    except OSError:
        return None


class Auth:
    def __init__(self, config_dir):
        self.auth_file = config_dir / "auth.json"
        if not self.auth_file.exists():
            raise SystemExit(f"No password is set. Run: python3 sender_ws.py --set-password  (stores {self.auth_file})")
        self._load_password()
        # Sessions survive a restart of the sender, so a viewer that reconnects is not signed out. Only a hash of
        # each token is kept on disk, with its expiry in wall-clock seconds.
        self.session_file = config_dir / "sessions.json"
        self.sessions = self._load_sessions()   # sha256(token) -> expiry (epoch seconds)
        self.session_stamp = _mtime(self.session_file)
        self.failures = {}       # address -> [timestamps]
        self.checked_at = 0.0
        self.login_lock = None   # made on first use, inside the event loop

    def _load_password(self):
        data = json.loads(self.auth_file.read_text())
        self.salt = bytes.fromhex(data["salt"])
        self.hash = bytes.fromhex(data["hash"])
        self.auth_stamp = _mtime(self.auth_file)

    def refresh(self):
        """Pick up a password set (and sessions ended) by --set-password while the sender runs. At most once a
        second; called on every sign-in check."""
        now = time.monotonic()
        if now - self.checked_at < 1.0:
            return
        self.checked_at = now
        if _mtime(self.auth_file) != self.auth_stamp:
            try:
                self._load_password()
            except (OSError, ValueError, KeyError):
                pass             # half written: the next check reads it
        if _mtime(self.session_file) != self.session_stamp:
            self.sessions = self._load_sessions()
            self.session_stamp = _mtime(self.session_file)

    def check_password(self, password):
        """scrypt costs about 0.1 s of CPU: run it off the event loop (check_password_async)."""
        return hmac.compare_digest(_hash(password, self.salt), self.hash)

    async def check_password_async(self, password):
        return await asyncio.get_running_loop().run_in_executor(None, self.check_password, password)

    @staticmethod
    def _key(token):
        return hashlib.sha256(token.encode()).hexdigest()

    def _load_sessions(self):
        try:
            data = json.loads(self.session_file.read_text())
        except (OSError, ValueError):
            return {}
        now = time.time()
        return {k: v for k, v in data.items() if isinstance(v, (int, float)) and v > now}

    def _save_sessions(self):
        now = time.time()
        self.sessions = {k: v for k, v in self.sessions.items() if v > now}
        _write_private(self.session_file, self.sessions)
        self.session_stamp = _mtime(self.session_file)

    def new_session(self):
        token = secrets.token_urlsafe(32)
        self.sessions[self._key(token)] = time.time() + SESSION_SECONDS
        self._save_sessions()
        return token

    def valid(self, request):
        return self.session_key(request) is not None

    def session_key(self, request):
        """The signed-in session this request belongs to, or None."""
        token = request.cookies.get(COOKIE)
        if not token:
            return None
        key = self._key(token)
        return key if self.live(key) else None

    def live(self, key):
        """Whether a session is still signed in: an open stream checks this every few seconds."""
        self.refresh()
        expiry = self.sessions.get(key)
        if expiry is None or expiry < time.time():
            if self.sessions.pop(key, None) is not None:
                self._save_sessions()
            return False
        return True

    def end_session(self, request):
        if self.sessions.pop(self._key(request.cookies.get(COOKIE, "")), None) is not None:
            self._save_sessions()

    def blocked(self, address):
        now = time.monotonic()
        for key in list(self.failures):
            self.failures[key] = [t for t in self.failures[key] if now - t < FAILED_LOGIN_WINDOW]
            if not self.failures[key]:
                del self.failures[key]
        total = sum(len(v) for v in self.failures.values())
        return len(self.failures.get(address, [])) >= FAILED_LOGIN_LIMIT or total >= FAILED_LOGIN_TOTAL

    def failed(self, address):
        self.failures.setdefault(address, []).append(time.monotonic())


# Web handlers

LOGIN_PAGE = """<!doctype html>
<html lang="en"><head><meta charset="utf-8"><title>Heliostat: sign in</title>
<meta name="viewport" content="width=device-width, initial-scale=1">
<style>
  html, body { height: 100%; margin: 0; background: #111; color: #ddd; font: 15px/1.5 system-ui, sans-serif; }
  body { display: grid; place-items: center; }
  form { display: grid; gap: 10px; width: 280px; }
  input, button { font: inherit; padding: 8px 10px; border-radius: 6px; border: 1px solid #444; background: #1c1c1c; color: #eee; }
  button { background: #2d5b9a; border-color: #2d5b9a; cursor: pointer; }
  .error { color: #f08a8a; min-height: 1.5em; }
</style></head>
<body><form method="post" action="/login">
  <strong>Heliostat</strong>
  <input type="password" name="password" autocomplete="current-password" placeholder="Password" autofocus required>
  <button type="submit">Sign in</button>
  <div class="error">{error}</div>
</form></body></html>"""


def login_page(error=""):
    return web.Response(text=LOGIN_PAGE.replace("{error}", error), content_type="text/html")


async def get_login(request):
    if request.app["auth"].valid(request):
        raise web.HTTPFound("/")
    return login_page()


async def post_login(request):
    auth = request.app["auth"]
    address = request.remote or "unknown"
    if auth.blocked(address):
        return web.Response(status=429, text="Too many failed sign-ins. Wait a few minutes.")
    form = await request.post()
    # One attempt at a time, and the limit checked again once it is this one's turn: requests sent in parallel
    # all passed the check above before any failure was counted.
    if auth.login_lock is None:
        auth.login_lock = asyncio.Lock()
    async with auth.login_lock:
        auth.refresh()
        if auth.blocked(address):
            return web.Response(status=429, text="Too many failed sign-ins. Wait a few minutes.")
        ok = await auth.check_password_async(str(form.get("password", "")))
        if not ok:
            auth.failed(address)
    if not ok:
        await asyncio.sleep(0.5)
        response = login_page("Wrong password.")
        response.set_status(401)
        return response
    response = web.HTTPFound("/")
    response.set_cookie(COOKIE, auth.new_session(), max_age=SESSION_SECONDS, path="/", httponly=True,
                        secure=request.app["tls"], samesite="Strict")
    raise response


async def logout(request):
    request.app["auth"].end_session(request)
    response = web.HTTPFound("/login")
    response.del_cookie(COOKIE, path="/")
    raise response


@web.middleware
async def guard(request, handler):
    """Everything but the login page needs a session; the WebSocket also needs a same-origin Origin header."""
    app = request.app
    if request.path not in ("/login", "/logout"):
        if not app["auth"].valid(request):
            if request.path == "/ws":
                raise web.HTTPUnauthorized(text="Sign in first.")
            raise web.HTTPFound("/login")
        if request.path == "/ws":
            origin = request.headers.get("Origin", "")
            expected = f"{'https' if app['tls'] else 'http'}://{request.host}"
            if origin != expected:
                raise web.HTTPForbidden(text="This stream can only be opened from its own page.")
    response = await handler(request)
    if not isinstance(response, web.WebSocketResponse):
        for name, value in app["security_headers"].items():
            response.headers.setdefault(name, value)
        if app["tls"]:
            response.headers.setdefault("Strict-Transport-Security", "max-age=31536000")
    return response


def script_hash(source):
    """The CSP source that allows one inline script: the hash of its text, exactly as it stands in the page."""
    return "'sha256-" + base64.b64encode(hashlib.sha256(source.encode()).digest()).decode() + "'"


def install(app, auth, tls, inline_scripts=()):
    app["auth"] = auth
    app["tls"] = tls
    hashes = "".join(" " + script_hash(s) for s in inline_scripts)
    app["security_headers"] = {**SECURITY_HEADERS, "Content-Security-Policy": CSP.format(hashes=hashes)}
    app.middlewares.append(guard)
    app.add_routes([web.get("/login", get_login), web.post("/login", post_login), web.get("/logout", logout)])


# HTTPS

def tls_context(config_dir, cert=None, key=None):
    """An SSL context from the given certificate, or from a self-signed one made once in the config directory."""
    if not cert:
        tls_dir = config_dir / "tls"
        cert, key = tls_dir / "self-signed.crt", tls_dir / "self-signed.key"
        if not cert.exists():
            tls_dir.mkdir(parents=True, exist_ok=True)
            names = {"localhost", socket.gethostname(), socket.getfqdn()}
            san = ",".join(sorted({f"DNS:{n}" for n in names if n} | {"IP:127.0.0.1"} | _addresses()))
            subprocess.run(["openssl", "req", "-x509", "-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:P-256",
                            "-nodes", "-days", "825", "-subj", "/CN=Heliostat", "-addext", f"subjectAltName={san}",
                            "-keyout", str(key), "-out", str(cert)], check=True, capture_output=True)
            os.chmod(key, 0o600)
    context = ssl.create_default_context(ssl.Purpose.CLIENT_AUTH)
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    context.load_cert_chain(str(cert), str(key))
    fingerprint = subprocess.run(["openssl", "x509", "-in", str(cert), "-noout", "-fingerprint", "-sha256"],
                                 capture_output=True, text=True).stdout.strip()
    return context, cert, fingerprint


def _addresses():
    try:
        out = subprocess.run(["hostname", "-I"], capture_output=True, text=True).stdout.split()
    except OSError:
        return set()
    return {f"IP:{a}" for a in out if ":" not in a}
