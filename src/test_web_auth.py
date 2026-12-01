#!/usr/bin/env python3
"""Tests for web_auth.py: the password file, sessions, the sign-in limiter, and what the guard lets through.

They run a small aiohttp app with the same guard and the same kinds of route as sender_ws.py (a page, a script, a
WebSocket), so no capture or GStreamer is needed. auth_test.py makes the same kind of check against a real sender.
"""
import asyncio
import hashlib
import json
import os
import pathlib
import shutil
import stat
import sys
import tempfile
import time
import types
import unittest
import warnings
from unittest import mock

try:
    import aiohttp
    from aiohttp import web
    from aiohttp.test_utils import TestClient, TestServer
    import web_auth
except ImportError:
    raise unittest.SkipTest("aiohttp is not installed")

PASSWORD = "correct horse battery"
FAST = {"n": 2 ** 4, "r": 8, "p": 1}    # scrypt at a cost that keeps the tests quick


def mode(path):
    return stat.S_IMODE(os.stat(path).st_mode)


def write_auth(config, password=PASSWORD, scrypt=FAST):
    """A password file as --set-password leaves it."""
    config.mkdir(exist_ok=True)
    salt = bytes(range(16))
    data = {"salt": salt.hex(), "hash": web_auth._hash(password, salt, scrypt or web_auth.SCRYPT).hex()}
    if scrypt:
        data["scrypt"] = scrypt
    (config / "auth.json").write_text(json.dumps(data))


def set_password(config, line):
    """Run --set-password with one line on stdin, at the quick cost."""
    stdin = types.SimpleNamespace(isatty=lambda: False, readline=lambda: line)
    with mock.patch.object(web_auth, "SCRYPT", FAST), mock.patch.object(sys, "stdin", stdin), \
            mock.patch("builtins.print"):
        web_auth.set_password(config)


def browser(session="", device="", remote="192.0.2.1"):
    """What Auth reads of a request."""
    cookies = {name: value for name, value in ((web_auth.COOKIE, session), (web_auth.DEVICE_COOKIE, device)) if value}
    return types.SimpleNamespace(cookies=cookies, remote=remote)


class Config(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.config = pathlib.Path(self.tmp.name) / "heliostat"


class PasswordFile(Config):
    def test_set_password_stores_a_private_hash_that_checks(self):
        set_password(self.config, PASSWORD + "\r\n")
        self.assertEqual(mode(self.config), 0o700)
        self.assertEqual(mode(self.config / "auth.json"), 0o600)
        self.assertNotIn(PASSWORD, (self.config / "auth.json").read_text())
        auth = web_auth.Auth(self.config)
        self.assertTrue(auth.check_password(PASSWORD))      # the line ending is not part of the password
        self.assertFalse(auth.check_password(PASSWORD + "\r"))
        self.assertFalse(auth.check_password(""))

    def test_a_short_or_empty_password_changes_nothing(self):
        for line in ("", "\n", "eleven char\n"):
            with self.assertRaises(SystemExit):
                set_password(self.config, line)
            self.assertFalse((self.config / "auth.json").exists())

    def test_a_leftover_temporary_file_does_not_widen_the_mode(self):
        self.config.mkdir()
        (self.config / "auth.tmp").write_text("left behind")
        os.chmod(self.config / "auth.tmp", 0o644)
        set_password(self.config, PASSWORD + "\n")
        self.assertEqual(mode(self.config / "auth.json"), 0o600)

    def test_the_cost_in_the_file_is_the_cost_used(self):
        write_auth(self.config, scrypt=FAST)     # not the cost in web_auth.SCRYPT
        self.assertTrue(web_auth.Auth(self.config).check_password(PASSWORD))
        self.assertFalse(web_auth.Auth(self.config).check_password(PASSWORD + "x"))

    def test_a_file_without_a_cost_uses_the_default(self):
        write_auth(self.config, scrypt=None)
        self.assertTrue(web_auth.Auth(self.config).check_password(PASSWORD))

    def test_text_that_cannot_be_encoded_is_a_wrong_password(self):
        write_auth(self.config)
        self.assertFalse(web_auth.Auth(self.config).check_password("\ud800" * 12))


class Sessions(Config):
    def setUp(self):
        super().setUp()
        write_auth(self.config)

    def test_a_session_survives_a_restart_and_only_its_hash_is_stored(self):
        token = web_auth.Auth(self.config).new_session()
        self.assertGreaterEqual(len(token), 43)             # 32 random bytes
        self.assertNotEqual(token, web_auth.Auth(self.config).new_session())
        self.assertEqual(mode(self.config / "sessions.json"), 0o600)
        self.assertNotIn(token, (self.config / "sessions.json").read_text())
        self.assertTrue(web_auth.Auth(self.config).valid(browser(token)))
        self.assertFalse(web_auth.Auth(self.config).valid(browser(token + "x")))
        self.assertFalse(web_auth.Auth(self.config).valid(browser()))

    def test_a_session_ends_at_its_expiry(self):
        auth = web_auth.Auth(self.config)
        token = auth.new_session()
        with mock.patch.object(web_auth.time, "time", return_value=time.time() + web_auth.SESSION_SECONDS + 1):
            self.assertFalse(auth.valid(browser(token)))
            self.assertFalse(web_auth.Auth(self.config).valid(browser(token)))

    def test_a_sessions_file_from_before_still_works(self):
        """Before sessions were tied to the password the file was just sha256(token) -> expiry."""
        token = "a-token-from-the-old-version"
        old = {hashlib.sha256(token.encode()).hexdigest(): time.time() + 3600}
        (self.config / "sessions.json").write_text(json.dumps(old))
        auth = web_auth.Auth(self.config)
        self.assertTrue(auth.valid(browser(token)))
        auth.new_session()                                  # rewrites the file in today's layout
        self.assertTrue(web_auth.Auth(self.config).valid(browser(token)))

    def test_a_new_password_ends_every_session(self):
        running = web_auth.Auth(self.config)
        token = running.new_session()
        set_password(self.config, "another password entirely\n")
        self.assertFalse(web_auth.Auth(self.config).valid(browser(token)))
        # The sender that was running through the change writes its sessions again before it is restarted.
        other = running.new_session()
        after = web_auth.Auth(self.config)
        self.assertFalse(after.valid(browser(token)))
        self.assertFalse(after.valid(browser(other)))

    def test_a_damaged_sessions_file_is_no_sessions(self):
        for text in ("", "[1, 2]", '{"sessions": 5}', '{"abc": "soon"}', "{"):
            (self.config / "sessions.json").write_text(text)
            self.assertEqual(web_auth.Auth(self.config).sessions, {})


class Limiter(Config):
    def setUp(self):
        super().setUp()
        write_auth(self.config)
        self.auth = web_auth.Auth(self.config)

    def fail(self, key, times):
        for _ in range(times):
            self.assertFalse(self.auth.blocked(key))
            self.auth.failed(key)

    def test_an_address_is_blocked_after_its_limit_and_freed_after_the_window(self):
        self.fail("192.0.2.1", web_auth.FAILED_LOGIN_LIMIT)
        self.assertTrue(self.auth.blocked("192.0.2.1"))
        self.assertFalse(self.auth.blocked("192.0.2.2"))
        later = time.monotonic() + web_auth.FAILED_LOGIN_WINDOW + 1
        with mock.patch.object(web_auth.time, "monotonic", return_value=later):
            self.assertFalse(self.auth.blocked("192.0.2.1"))
            self.assertEqual(self.auth.failures, {})

    def test_many_addresses_reach_the_overall_limit_and_no_more_is_remembered(self):
        for i in range(1000):
            if not self.auth.blocked(f"2001:db8::{i:x}"):
                self.auth.failed(f"2001:db8::{i:x}")
        self.assertTrue(self.auth.blocked("198.51.100.7"))
        self.assertEqual(sum(len(v) for v in self.auth.failures.values()), web_auth.FAILED_LOGIN_TOTAL)

    def test_a_browser_that_signed_in_before_is_not_locked_out_by_others(self):
        device = self.auth.new_device()
        owner = self.auth.limit_key(browser(device=device))
        self.assertNotEqual(owner, self.auth.limit_key(browser()))
        for i in range(web_auth.FAILED_LOGIN_TOTAL):
            self.auth.failed(f"203.0.113.{i}")
        self.auth.failed("192.0.2.1")                       # the owner's own address too
        self.assertTrue(self.auth.blocked(self.auth.limit_key(browser())))
        self.assertFalse(self.auth.blocked(owner))
        # It still has a limit of its own, which does not count against anyone else.
        self.fail(owner, web_auth.FAILED_LOGIN_LIMIT)
        self.assertTrue(self.auth.blocked(owner))
        self.assertFalse(self.auth.blocked(self.auth.limit_key(browser(device=self.auth.new_device()))))

    def test_a_made_up_device_cookie_counts_as_its_address(self):
        real = self.auth.new_device()
        device_id, mac = real.split(".")
        for forged in ("x", "x.", ".x", device_id, device_id + "." + "0" * 64, "other." + mac, real + "0",
                       device_id + ".café"):
            self.assertEqual(self.auth.limit_key(browser(device=forged)), "192.0.2.1", forged)

    def test_a_device_cookie_stops_with_the_password(self):
        device = self.auth.new_device()
        write_auth(self.config, "another password entirely")
        self.assertEqual(web_auth.Auth(self.config).limit_key(browser(device=device)), "192.0.2.1")


async def page(_request):
    return web.Response(text="the page", content_type="text/html")


async def script(_request):
    return web.Response(text="// script", content_type="text/javascript")


async def socket(request):
    ws = web.WebSocketResponse()
    await ws.prepare(request)
    await ws.send_str("video")
    async for _ in ws:
        pass
    return ws


class Server(unittest.IsolatedAsyncioTestCase):
    tls = False

    async def asyncSetUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.config = pathlib.Path(tmp.name)
        write_auth(self.config)
        self.auth = web_auth.Auth(self.config)
        app = web.Application()
        warnings.simplefilter("ignore", web.NotAppKeyWarning)   # web_auth and sender_ws name their app keys by string
        web_auth.install(app, self.auth, tls=self.tls)
        app.add_routes([web.get("/", page), web.get("/input.js", script), web.get("/ws", socket),
                        web.get("/another-socket", socket)])
        self.server = TestServer(app)
        self.client = await self.new_client()
        self.origin = str(self.client.make_url("")).rstrip("/")

    async def new_client(self):
        """A browser with its own cookies."""
        client = TestClient(self.server)
        await client.start_server()
        self.addAsyncCleanup(client.close)
        return client

    async def sign_in(self, client=None, password=PASSWORD, **kwargs):
        return await (client or self.client).post("/login", data={"password": password}, allow_redirects=False,
                                                  **kwargs)

    async def wrong(self, count, client=None):
        """That many wrong passwords at once (each answer is held back for half a second)."""
        replies = await asyncio.gather(*(self.sign_in(client, "not the password") for _ in range(count)))
        return sorted(r.status for r in replies)

    async def open_socket(self, path="/ws", origin=None, client=None):
        headers = {} if origin is None else {"Origin": origin}
        return await (client or self.client).ws_connect(path, headers=headers)

    def assert_headers(self, response):
        for name in web_auth.SECURITY_HEADERS:
            self.assertIn(name, response.headers, f"{name} on a {response.status}")
        self.assertEqual(response.headers["Cache-Control"], "no-store")
        self.assertIn("frame-ancestors 'none'", response.headers["Content-Security-Policy"])


class WithoutASession(Server):
    async def test_pages_redirect_to_the_sign_in_page(self):
        for path in ("/", "/input.js", "/no-such-page", "/web_auth.py", "/..%2f..%2fetc/passwd"):
            r = await self.client.get(path, allow_redirects=False)
            self.assertEqual((r.status, r.headers.get("Location")), (302, "/login"), path)
            self.assert_headers(r)

    async def test_a_socket_is_refused(self):
        for path in ("/ws", "/another-socket"):
            with self.assertRaises(aiohttp.WSServerHandshakeError) as refused:
                await self.open_socket(path, origin=self.origin)
            self.assertEqual(refused.exception.status, 401)
        self.client.session.cookie_jar.update_cookies({web_auth.COOKIE: "made-up"}, self.client.make_url("/"))
        with self.assertRaises(aiohttp.WSServerHandshakeError) as refused:
            await self.open_socket(origin=self.origin)
        self.assertEqual(refused.exception.status, 401)
        self.assert_headers(refused.exception)

    async def test_the_sign_in_page_is_served_and_not_cached(self):
        r = await self.client.get("/login")
        self.assertEqual(r.status, 200)
        self.assertIn('name="password"', await r.text())
        self.assert_headers(r)
        self.assertEqual(r.headers["X-Frame-Options"], "DENY")
        self.assertEqual(r.headers["X-Content-Type-Options"], "nosniff")

    async def test_a_wrong_password_gives_no_session(self):
        r = await self.sign_in(password="not the password")
        self.assertEqual(r.status, 401)
        self.assertNotIn("Set-Cookie", r.headers)
        self.assert_headers(r)
        self.assertEqual((await self.client.get("/", allow_redirects=False)).status, 302)

    async def test_a_body_that_is_not_a_form_is_refused_without_an_error(self):
        form = "application/x-www-form-urlencoded"
        for body, content_type in ((b"password=\xff\xfe", form), (b"password=x", form + "; charset=no-such"),
                                   (b"", form), (b"{}", "application/json")):
            r = await self.client.post("/login", data=body, headers={"Content-Type": content_type},
                                       allow_redirects=False)
            self.assertIn(r.status, (400, 401), (body, content_type))
            self.assertNotIn("Set-Cookie", r.headers)


class SigningIn(Server):
    tls = True      # the flag only: the cookie and header rules of HTTPS, over the test's plain connection

    async def test_the_right_password_gives_a_guarded_cookie(self):
        r = await self.sign_in()
        self.assertEqual((r.status, r.headers["Location"]), (302, "/"))
        self.assert_headers(r)
        self.assertIn("max-age=", r.headers["Strict-Transport-Security"])
        cookies = {c.split("=", 1)[0]: c.lower() for c in r.headers.getall("Set-Cookie")}
        self.assertEqual(set(cookies), {web_auth.COOKIE, web_auth.DEVICE_COOKIE})
        for cookie in cookies.values():
            for flag in ("httponly", "secure", "samesite=strict"):
                self.assertIn(flag, cookie)
        self.assertIn("path=/;", cookies[web_auth.COOKIE] + ";")
        self.assertIn("path=/login", cookies[web_auth.DEVICE_COOKIE])     # sent to the sign-in page only


class SignedIn(Server):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.assertEqual((await self.sign_in()).status, 302)

    async def test_pages_load_with_the_headers(self):
        for path in ("/", "/input.js"):
            r = await self.client.get(path, allow_redirects=False)
            self.assertEqual(r.status, 200, path)
            self.assert_headers(r)
        r = await self.client.get("/login", allow_redirects=False)
        self.assertEqual((r.status, r.headers["Location"]), (302, "/"))

    async def test_only_the_fixed_routes_exist(self):
        for path in ("/web_auth.py", "/auth.json", "/input.js/", "/..%2fweb_auth.py", "/%2e%2e/%2e%2e/etc/passwd",
                     "/input.js/..%2f..%2fauth.json"):
            r = await self.client.get(path, allow_redirects=False)
            self.assertEqual(r.status, 404, path)
            self.assert_headers(r)

    async def test_a_socket_opens_only_from_its_own_page(self):
        other_port = self.origin.rsplit(":", 1)[0] + ":1"
        for path in ("/ws", "/another-socket"):
            for origin in ("https://evil.example", None, "null", other_port, self.origin.replace("http", "https"),
                           self.origin + ".evil.example"):
                with self.assertRaises(aiohttp.WSServerHandshakeError, msg=(path, origin)) as refused:
                    await self.open_socket(path, origin)
                self.assertEqual(refused.exception.status, 403)
            ws = await self.open_socket(path, self.origin)
            self.assertEqual(await ws.receive_str(timeout=5), "video")
            await ws.close()
        await asyncio.sleep(0)
        self.assertEqual(self.auth.streams, {})

    async def test_signing_out_ends_the_session_and_cuts_its_streams(self):
        ws = await self.open_socket(origin=self.origin)
        self.assertEqual(await ws.receive_str(timeout=5), "video")
        # A second browser with its own session is left alone.
        other = await self.new_client()
        self.assertEqual((await self.sign_in(other)).status, 302)
        other_ws = await self.open_socket(origin=self.origin, client=other)
        self.assertEqual(await other_ws.receive_str(timeout=5), "video")

        r = await self.client.get("/logout", allow_redirects=False)
        self.assertEqual((r.status, r.headers["Location"]), (302, "/login"))
        self.assert_headers(r)
        message = await ws.receive(timeout=5)
        self.assertIn(message.type, (aiohttp.WSMsgType.CLOSE, aiohttp.WSMsgType.CLOSED, aiohttp.WSMsgType.ERROR))
        self.assertEqual((await self.client.get("/", allow_redirects=False)).status, 302)
        with self.assertRaises(aiohttp.WSServerHandshakeError):
            await self.open_socket(origin=self.origin)

        await other_ws.send_str("still here")
        with self.assertRaises(asyncio.TimeoutError):
            await other_ws.receive(timeout=0.3)
        self.assertEqual((await other.get("/", allow_redirects=False)).status, 200)
        await other_ws.close()

    async def test_another_site_cannot_sign_the_viewer_out(self):
        for site in ("cross-site", "same-site"):
            r = await self.client.get("/logout", headers={"Sec-Fetch-Site": site}, allow_redirects=False)
            self.assertEqual(r.status, 403, site)
            self.assertNotIn("Set-Cookie", r.headers)
            self.assert_headers(r)
        self.assertEqual((await self.client.get("/", allow_redirects=False)).status, 200)
        # Typed into the address bar, or from the page itself, it works.
        r = await self.client.get("/logout", headers={"Sec-Fetch-Site": "none"}, allow_redirects=False)
        self.assertEqual(r.status, 302)
        self.assertEqual((await self.client.get("/", allow_redirects=False)).status, 302)

    async def test_another_site_cannot_post_but_a_link_from_it_works(self):
        fresh = await self.new_client()
        r = await self.sign_in(fresh, headers={"Sec-Fetch-Site": "cross-site"})
        self.assertEqual(r.status, 403)
        self.assertNotIn("Set-Cookie", r.headers)
        r = await self.sign_in(fresh, headers={"Sec-Fetch-Site": "same-origin"})
        self.assertEqual(r.status, 302)
        r = await self.client.get("/", headers={"Sec-Fetch-Site": "cross-site"}, allow_redirects=False)
        self.assertEqual(r.status, 200)


class SignInLimit(Server):
    async def test_wrong_passwords_from_one_address_are_limited(self):
        limit = web_auth.FAILED_LOGIN_LIMIT
        self.assertEqual(await self.wrong(limit), [401] * limit)
        self.assertEqual(await self.wrong(2), [429, 429])
        r = await self.sign_in()                             # no use guessing right while blocked
        self.assertEqual(r.status, 429)
        self.assertNotIn("Set-Cookie", r.headers)

    async def test_held_back_bodies_do_not_get_past_the_limit(self):
        """Every request is in, and past the first check, before any of them sends its password."""
        limit, count = web_auth.FAILED_LOGIN_LIMIT, 20
        release = asyncio.Event()

        async def body():
            await release.wait()
            yield b"password=not+the+password"

        posts = [asyncio.ensure_future(self.client.post(
            "/login", data=body(), headers={"Content-Type": "application/x-www-form-urlencoded"},
            allow_redirects=False)) for _ in range(count)]
        await asyncio.sleep(0.3)
        release.set()
        statuses = sorted(r.status for r in await asyncio.gather(*posts))
        self.assertEqual(statuses, [401] * limit + [429] * (count - limit))
        self.assertEqual(sum(len(v) for v in self.auth.failures.values()), limit)

    async def test_the_owner_can_sign_in_while_everyone_else_is_blocked(self):
        self.assertEqual((await self.sign_in()).status, 302)   # this browser now has the device cookie
        await self.client.get("/logout", allow_redirects=False)
        attacker = await self.new_client()                      # same address as the owner, as behind a proxy
        self.assertEqual(await self.wrong(web_auth.FAILED_LOGIN_LIMIT, attacker), [401] * web_auth.FAILED_LOGIN_LIMIT)
        self.assertEqual((await self.sign_in(attacker)).status, 429)
        stranger = await self.new_client()
        stranger.session.cookie_jar.update_cookies({web_auth.DEVICE_COOKIE: "made-up." + "0" * 64},
                                                   stranger.make_url("/login"))
        self.assertEqual((await self.sign_in(stranger)).status, 429)

        r = await self.sign_in()
        self.assertEqual(r.status, 302)
        self.assertNotIn(web_auth.DEVICE_COOKIE, r.headers.get("Set-Cookie", ""))  # it keeps the one it has
        self.assertEqual((await self.client.get("/", allow_redirects=False)).status, 200)

    async def test_a_known_browser_has_a_limit_of_its_own(self):
        self.assertEqual((await self.sign_in()).status, 302)
        await self.client.get("/logout", allow_redirects=False)
        limit = web_auth.FAILED_LOGIN_LIMIT
        self.assertEqual(await self.wrong(limit + 2), [401] * limit + [429, 429])
        self.assertEqual((await self.sign_in()).status, 429)
        self.assertEqual((await self.sign_in(await self.new_client())).status, 302)   # nobody else is affected


@unittest.skipUnless(shutil.which("openssl"), "openssl is not installed")
class SelfSigned(Config):
    def test_the_certificate_is_made_once_with_a_private_key(self):
        context, cert, fingerprint = web_auth.tls_context(self.config)
        self.assertEqual(mode(self.config / "tls"), 0o700)
        self.assertEqual(mode(self.config / "tls" / "self-signed.key"), 0o600)
        self.assertEqual(cert, self.config / "tls" / "self-signed.crt")
        self.assertIn("BEGIN CERTIFICATE", cert.read_text())
        self.assertNotIn("PRIVATE KEY", cert.read_text())
        self.assertGreaterEqual(context.minimum_version, web_auth.ssl.TLSVersion.TLSv1_2)
        self.assertTrue(fingerprint)
        self.assertEqual(web_auth.tls_context(self.config)[2], fingerprint)


if __name__ == "__main__":
    unittest.main()
