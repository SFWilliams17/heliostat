"""HTTPS and a password login for the sender.

- HTTPS: a certificate you supply (`--cert`, `--key`), or else a self-signed one made on first start and kept in the
  config directory. Browsers warn about a self-signed certificate; a real one (for example from `tailscale cert` or
  Let's Encrypt) does not.
- Login: one password, stored only as a scrypt hash in `<config>/auth.json`. Set it with
  `python3 sender_ws.py --set-password` (it asks twice, or reads one line from stdin). A correct password gives a
  session cookie (HttpOnly, Secure, SameSite=Strict) that the page and its WebSocket need.
- The WebSocket also checks that the page asking for it came from this server (Origin header), so another site
  cannot open the stream in your browser.
- Failed logins are slowed down and limited per address. A browser that has signed in before keeps a second cookie
  that gives it a limit of its own, so someone else's wrong guesses cannot lock the owner out.
- Setting a new password signs every browser out.
"""
import asyncio
import datetime
import getpass
import hashlib
import hmac
import ipaddress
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
DEVICE_COOKIE = "heliostat_device"
DEVICE_SECONDS = 365 * 86400
FAILED_LOGIN_LIMIT = 5          # per address, per window
FAILED_LOGIN_TOTAL = 30         # all addresses together, per window (one user, so this is generous)
FAILED_LOGIN_WINDOW = 300       # seconds
SCRYPT = {"n": 2 ** 15, "r": 8, "p": 1}

SECURITY_HEADERS = {
    "Content-Security-Policy": ("default-src 'self'; script-src 'self' 'unsafe-inline'; "
                                "style-src 'self' 'unsafe-inline'; connect-src 'self'; img-src 'self' data:; "
                                "frame-ancestors 'none'; base-uri 'none'; form-action 'self'"),
    "Referrer-Policy": "no-referrer",
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Cache-Control": "no-store",
}


def default_config_dir():
    return pathlib.Path(os.environ.get("XDG_CONFIG_HOME", pathlib.Path.home() / ".config")) / "heliostat"


# Password

def _hash(password, salt, scrypt):
    return hashlib.scrypt(password.encode(), salt=salt, maxmem=128 * 1024 * 1024, dklen=32,
                          n=scrypt["n"], r=scrypt["r"], p=scrypt["p"])


def _write_private(path, data):
    """Write JSON that only the owner can read, so that a crash leaves either the old file or the new one."""
    tmp = path.with_suffix(".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        os.fchmod(fd, 0o600)    # the mode given to open is ignored when a file of that name was left behind
        json.dump(data, f)
        f.flush()
        os.fsync(fd)
    os.replace(tmp, path)


def set_password(config_dir):
    """Ask for a new password (twice on a terminal, one line from stdin otherwise) and store its hash."""
    if sys.stdin.isatty():
        first = getpass.getpass("New Heliostat password: ")
        if first != getpass.getpass("Same again: "):
            raise SystemExit("The two passwords differ; nothing was changed.")
    else:
        first = sys.stdin.readline().rstrip("\r\n")
    if len(first) < 12:
        raise SystemExit("Use at least 12 characters; nothing was changed.")
    salt = secrets.token_bytes(16)
    config_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    path = config_dir / "auth.json"
    _write_private(path, {"scrypt": SCRYPT, "salt": salt.hex(), "hash": _hash(first, salt, SCRYPT).hex()})
    # A new password signs everyone out. Sessions are also tied to the password they were made under (see
    # Auth._load_sessions), in case a sender that is still running writes this file again before it restarts.
    (config_dir / "sessions.json").unlink(missing_ok=True)
    print(f"Password set. Its hash is in {path}. Every browser has to sign in again.")


class Auth:
    def __init__(self, config_dir):
        path = config_dir / "auth.json"
        if not path.exists():
            raise SystemExit(f"No password is set. Run: python3 sender_ws.py --set-password  (stores {path})")
        data = json.loads(path.read_text())
        self.salt = bytes.fromhex(data["salt"])
        self.hash = bytes.fromhex(data["hash"])
        # The cost the hash was made with, so a later change of SCRYPT does not shut out a password set before it.
        self.scrypt = {name: int((data.get("scrypt") or SCRYPT)[name]) for name in ("n", "r", "p")}
        # Sessions survive a restart of the sender, so a viewer that reconnects is not signed out. Only a hash of
        # each token is kept on disk, with its expiry in wall-clock seconds.
        self.session_file = config_dir / "sessions.json"
        self.sessions = self._load_sessions()   # sha256(token) -> expiry (epoch seconds)
        self.failures = {}       # address, or ("device", id) for a browser that has signed in before -> [timestamps]
        self.streams = {}        # sha256(token) -> the WebSocket requests open under that session

    def check_password(self, password):
        try:
            return hmac.compare_digest(_hash(password, self.salt, self.scrypt), self.hash)
        except UnicodeError:    # text that cannot be encoded (a lone surrogate) is not the password
            return False

    def _password_id(self):
        """Names the current password in sessions.json; it tells a reader nothing that auth.json does not."""
        return hashlib.sha256(b"sessions:" + self.salt + self.hash).hexdigest()[:32]

    @staticmethod
    def _key(token):
        return hashlib.sha256(token.encode()).hexdigest()

    def _load_sessions(self):
        try:
            data = json.loads(self.session_file.read_text())
        except (OSError, ValueError):
            return {}
        if not isinstance(data, dict):
            return {}
        if isinstance(data.get("sessions"), dict):
            # Sessions made under another password are dropped: changing the password signs everyone out.
            if data.get("password") != self._password_id():
                return {}
            data = data["sessions"]
        # Otherwise the file is from before sessions were tied to the password: sha256(token) -> expiry. Keep those.
        now = time.time()
        return {k: v for k, v in data.items() if isinstance(v, (int, float)) and v > now}

    def _save_sessions(self):
        now = time.time()
        self.sessions = {k: v for k, v in self.sessions.items() if v > now}
        _write_private(self.session_file, {"password": self._password_id(), "sessions": self.sessions})

    def new_session(self):
        token = secrets.token_urlsafe(32)
        self.sessions[self._key(token)] = time.time() + SESSION_SECONDS
        self._save_sessions()
        return token

    def valid(self, request):
        token = request.cookies.get(COOKIE)
        if not token:
            return False
        key = self._key(token)
        expiry = self.sessions.get(key)
        if expiry is None or expiry < time.time():
            if self.sessions.pop(key, None) is not None:
                self._save_sessions()
            return False
        return True

    def end_session(self, request):
        key = self._key(request.cookies.get(COOKIE, ""))
        if self.sessions.pop(key, None) is not None:
            self._save_sessions()
        # Signing out also cuts the streams opened with that session; otherwise a copied cookie that is already
        # connected would keep the desktop.
        for stream in self.streams.pop(key, ()):
            if stream.transport is not None:
                stream.transport.abort()

    def hold_stream(self, request):
        """Remember a WebSocket request so that end_session can cut it. Returns what release_stream needs."""
        key = self._key(request.cookies.get(COOKIE, ""))
        self.streams.setdefault(key, []).append(request)
        return key

    def release_stream(self, key, request):
        streams = self.streams.get(key)
        if streams is not None:
            streams[:] = [stream for stream in streams if stream is not request]
            if not streams:
                del self.streams[key]

    # A browser that has signed in keeps a device cookie: a random id and its HMAC under the password hash, so it
    # needs no file and stops working when the password changes. It does not sign anyone in. It only gives that
    # browser its own count of failed sign-ins, apart from the per-address and overall limits, which anyone who can
    # reach the port (or who shares the owner's address behind a proxy) could otherwise fill to lock the owner out.

    def _device_mac(self, device_id):
        return hmac.new(self.hash, b"device:" + device_id.encode(), hashlib.sha256).hexdigest()

    def new_device(self):
        device_id = secrets.token_urlsafe(16)
        return f"{device_id}.{self._device_mac(device_id)}"

    def limit_key(self, request):
        """Whose failed sign-ins this request counts with: its device if it has signed in before, else its address."""
        device_id, _, mac = request.cookies.get(DEVICE_COOKIE, "").partition(".")
        if device_id and hmac.compare_digest(mac.encode(), self._device_mac(device_id).encode()):
            return ("device", device_id)
        return request.remote or "unknown"

    def blocked(self, key):
        now = time.monotonic()
        for k in list(self.failures):
            self.failures[k] = [t for t in self.failures[k] if now - t < FAILED_LOGIN_WINDOW]
            if not self.failures[k]:
                del self.failures[k]
        if len(self.failures.get(key, [])) >= FAILED_LOGIN_LIMIT:
            return True
        if isinstance(key, tuple):
            return False
        return sum(len(v) for k, v in self.failures.items() if not isinstance(k, tuple)) >= FAILED_LOGIN_TOTAL

    def failed(self, key):
        self.failures.setdefault(key, []).append(time.monotonic())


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


def too_many():
    return web.Response(status=429, text="Too many failed sign-ins. Wait a few minutes.")


async def post_login(request):
    auth = request.app["auth"]
    key = auth.limit_key(request)
    if auth.blocked(key):
        return too_many()
    try:
        form = await request.post()
    except (ValueError, LookupError):   # a body that is not text in a character set Python knows
        raise web.HTTPBadRequest(text="Not a sign-in form.")
    # Nothing between this check and failed() may wait. Reading the form waits for the client, so with only the
    # check above, any number of requests got a guess each by holding their bodies back until all had passed it.
    if auth.blocked(key):
        return too_many()
    if not auth.check_password(str(form.get("password", ""))):
        auth.failed(key)
        await asyncio.sleep(0.5)
        response = login_page("Wrong password.")
        response.set_status(401)
        return response
    response = web.HTTPFound("/")
    response.set_cookie(COOKIE, auth.new_session(), max_age=SESSION_SECONDS, path="/", httponly=True,
                        secure=request.app["tls"], samesite="Strict")
    if not isinstance(key, tuple):
        response.set_cookie(DEVICE_COOKIE, auth.new_device(), max_age=DEVICE_SECONDS, path="/login", httponly=True,
                            secure=request.app["tls"], samesite="Strict")
    raise response


async def logout(request):
    request.app["auth"].end_session(request)
    response = web.HTTPFound("/login")
    response.del_cookie(COOKIE, path="/")
    raise response


def _add_headers(response, tls):
    for name, value in SECURITY_HEADERS.items():
        response.headers.setdefault(name, value)
    if tls:
        response.headers.setdefault("Strict-Transport-Security", "max-age=31536000")


@web.middleware
async def guard(request, handler):
    """Everything but the login page needs a session; the WebSocket also needs a same-origin Origin header."""
    try:
        response = await _guarded(request, handler)
    except web.HTTPException as error:
        # Redirects and refusals are raised, here and in the handlers; they get the same headers as any reply.
        _add_headers(error, request.app["tls"])
        raise
    if not isinstance(response, web.WebSocketResponse):
        _add_headers(response, request.app["tls"])
    return response


async def _guarded(request, handler):
    app = request.app
    auth = app["auth"]
    # The session cookie is SameSite=Strict, but a site is wider than this server: another port on this host, or
    # another machine of the same tailnet, is the same site and its pages send the cookie. Chrome says where a
    # request came from; one from elsewhere may ask for pages (it cannot read them) but not sign in or out.
    elsewhere = request.headers.get("Sec-Fetch-Site", "same-origin") not in ("same-origin", "none")
    if elsewhere and (request.method not in ("GET", "HEAD") or request.path == "/logout"):
        raise web.HTTPForbidden(text="This can only be done from Heliostat's own page.")
    socket_wanted = request.path == "/ws" or request.headers.get("Upgrade", "").lower() == "websocket"
    if request.path not in ("/login", "/logout"):
        if not auth.valid(request):
            if socket_wanted:
                raise web.HTTPUnauthorized(text="Sign in first.")
            raise web.HTTPFound("/login")
        if socket_wanted:
            origin = request.headers.get("Origin", "")
            expected = f"{'https' if app['tls'] else 'http'}://{request.host}"
            if origin != expected:
                raise web.HTTPForbidden(text="This stream can only be opened from its own page.")
            key = auth.hold_stream(request)
            try:
                return await handler(request)
            finally:
                auth.release_stream(key, request)
    return await handler(request)


def install(app, auth, tls):
    app["auth"] = auth
    app["tls"] = tls
    app.middlewares.append(guard)
    app.add_routes([web.get("/login", get_login), web.post("/login", post_login), web.get("/logout", logout)])


# HTTPS

def tls_context(config_dir, cert=None, key=None):
    """An SSL context from the given certificate, or from a self-signed one made once in the config directory."""
    if not cert:
        tls_dir = config_dir / "tls"
        cert, key = tls_dir / "self-signed.crt", tls_dir / "self-signed.key"
        if not cert.exists():
            tls_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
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


# Chrome does not apply the click-through exception for the page's certificate to WebTransport. For a certificate it
# does not trust, the page has to name the certificate's SHA-256 (`serverCertificateHashes`), and Chrome accepts that
# only for an X.509v3 certificate with an ECDSA P-256 key that is valid for less than two weeks (MDN and the W3C
# WebTransport draft, section 14.4; Chromium 156 was also seen to accept 10 days, ECDSA P-256 and v3). So the QUIC
# server does not use the HTTPS certificate: it gets its own, short-lived and replaced while the sender runs.
QUIC_CERT_SECONDS = 10 * 86400
QUIC_CERT_BACKDATE = 300        # seconds before now that validity starts, for a viewer whose clock runs a little behind


def short_lived_certificate(lifetime=QUIC_CERT_SECONDS):
    """A self-signed certificate for WebTransport, made in memory so that its key never reaches a disk.

    Returns (certificate, private key, hex sha-256 of the certificate's DER form); the first two are objects from the
    `cryptography` package, which aioquic needs, so it is there whenever datagrams are. The names are the HTTPS
    certificate's, though Chrome does not check them when it is given the hash."""
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.x509.oid import NameOID

    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "Heliostat")])
    names = {n for n in {"localhost", socket.gethostname(), socket.getfqdn()} if n}
    alternatives = [x509.DNSName(n) for n in sorted(names)]
    addresses = {"127.0.0.1"} | {a[3:] for a in _addresses()}
    alternatives += [x509.IPAddress(ipaddress.ip_address(a)) for a in sorted(addresses)]
    now = datetime.datetime.now(datetime.timezone.utc)
    cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key())
            .serial_number(x509.random_serial_number())
            .not_valid_before(now - datetime.timedelta(seconds=QUIC_CERT_BACKDATE))
            .not_valid_after(now + datetime.timedelta(seconds=lifetime))
            .add_extension(x509.SubjectAlternativeName(alternatives), critical=False)
            .sign(key, hashes.SHA256()))
    digest = hashlib.sha256(cert.public_bytes(serialization.Encoding.DER)).hexdigest()
    return cert, key, digest
