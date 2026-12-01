#!/usr/bin/env python3
"""Checks a running sender's sign-in and socket rules over HTTPS. Reads the test password from a file; never prints it.

    python3 auth_test.py --url https://localhost:8082 --password-file ~/.config/heliostat/test-password

This is the check of a real sender, with capture and video behind the socket, so it is not one of the unit tests;
test_web_auth.py tests the same rules without a sender. Its last step uses up the failed sign-ins of the address it
runs from: a browser that has not signed in before cannot sign in from there for five minutes afterwards.
"""
import argparse
import asyncio
import pathlib
import ssl

import aiohttp


async def main(url, password, cafile):
    context = False if cafile == "insecure" else ssl.create_default_context(cafile=cafile)
    results = []

    def check(name, ok, detail=""):
        results.append(ok)
        print(f"{'PASS' if ok else 'FAIL'}  {name}{('  (' + detail + ')') if detail else ''}")

    jar = aiohttp.CookieJar(unsafe=True)
    async with aiohttp.ClientSession(cookie_jar=jar, connector=aiohttp.TCPConnector(ssl=context)) as s:
        r = await s.get(url + "/", allow_redirects=False)
        check("page without sign-in redirects to /login", r.status == 302 and r.headers.get("Location") == "/login")
        check("the redirect has the security headers too", all(h in r.headers for h in (
            "Content-Security-Policy", "Strict-Transport-Security", "X-Frame-Options", "Cache-Control")))
        r = await s.get(url + "/input.js", allow_redirects=False)
        check("script without sign-in redirects", r.status == 302)
        try:
            await s.ws_connect(url.replace("https", "wss") + "/ws", origin=url)
            check("socket without sign-in is refused", False)
        except aiohttp.WSServerHandshakeError as e:
            check("socket without sign-in is refused", e.status == 401, f"status {e.status}")
        r = await s.post(url + "/login", data={"password": "wrong password, long enough"}, allow_redirects=False)
        check("wrong password is refused", r.status == 401)
        check("no cookie after a wrong password", len(jar) == 0)
        r = await s.post(url + "/login", data={"password": password}, allow_redirects=False)
        cookie = next((c for c in r.headers.getall("Set-Cookie", []) if c.startswith("heliostat_session=")), "")
        check("right password signs in", r.status == 302 and cookie != "")
        flags = cookie.lower()
        check("cookie is HttpOnly, Secure, SameSite=Strict",
              all(f in flags for f in ("httponly", "secure", "samesite=strict")), cookie.partition(";")[2].strip())
        r = await s.get(url + "/", allow_redirects=False)
        check("page after sign-in loads", r.status == 200)
        check("security headers are set", all(h in r.headers for h in (
            "Content-Security-Policy", "Strict-Transport-Security", "X-Frame-Options", "Referrer-Policy")))
        try:
            await s.ws_connect(url.replace("https", "wss") + "/ws", origin="https://evil.example")
            check("socket from another site is refused", False)
        except aiohttp.WSServerHandshakeError as e:
            check("socket from another site is refused", e.status == 403, f"status {e.status}")
        ws = await s.ws_connect(url.replace("https", "wss") + "/ws", origin=url)
        got = None
        for _ in range(50):
            message = await asyncio.wait_for(ws.receive(), 10)
            if message.type == aiohttp.WSMsgType.BINARY:
                got = message.data
                break
        check("socket from its own page streams video", got is not None and got[0] == 1, f"{len(got or b'')} bytes")
        await s.get(url + "/logout", allow_redirects=False)
        r = await s.get(url + "/", allow_redirects=False)
        check("signing out ends the session", r.status == 302)
        closed = False
        try:
            for _ in range(500):    # frames already on their way come first
                message = await asyncio.wait_for(ws.receive(), 5)
                if message.type in (aiohttp.WSMsgType.CLOSE, aiohttp.WSMsgType.CLOSED, aiohttp.WSMsgType.ERROR):
                    closed = True
                    break
        except asyncio.TimeoutError:
            pass
        check("signing out closes the open socket", closed)
        await ws.close()
    async with aiohttp.ClientSession(connector=aiohttp.TCPConnector(ssl=context)) as s:
        statuses = []
        # One address (localhost can alternate between IPv4 and IPv6).
        single = url.replace("localhost", "127.0.0.1")
        for _ in range(7):
            r = await s.post(single + "/login", data={"password": "still wrong, long enough"}, allow_redirects=False)
            statuses.append(r.status)
        check("repeated wrong passwords are limited", statuses[-1] == 429, " ".join(map(str, statuses)))
    print(f"{sum(results)}/{len(results)} passed")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--url", default="https://localhost:8082")
    parser.add_argument("--password-file", required=True)
    parser.add_argument("--cafile", default="",
                        help="certificate to trust (e.g. the self-signed one); default: the system's CAs; 'insecure' skips checks")
    a = parser.parse_args()
    asyncio.run(main(a.url, pathlib.Path(a.password_file).expanduser().read_text().strip(), a.cafile or None))
