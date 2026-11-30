"""Open the sender's WebSocket as a signed-in viewer, for the host test tools (host_bench.py, host_probe.py).

Signs in with the password in a file (never printed), then connects with the session cookie and the page's own
Origin, as the browser does. Plain HTTP only, so run the sender with --insecure-http on 127.0.0.1 for these tests.
"""
import urllib.parse

import aiohttp
import websockets


async def connect(url, password_file):
    """Return a websockets connection to `url` (ws://host:port/ws), signed in when a password file is given."""
    if not password_file:
        return await websockets.connect(url, max_size=None)
    parts = urllib.parse.urlsplit(url)
    origin = f"http://{parts.netloc}"
    with open(password_file, encoding="utf-8") as f:
        password = f.read().strip()
    async with aiohttp.ClientSession() as session:
        async with session.post(f"{origin}/login", data={"password": password}, allow_redirects=False) as response:
            cookie = response.cookies.get("heliostat_session")
            if response.status != 302 or cookie is None:
                raise SystemExit(f"sign-in failed: HTTP {response.status}")
    headers = {"Cookie": f"heliostat_session={cookie.value}", "Origin": origin}
    try:
        return await websockets.connect(url, max_size=None, additional_headers=headers)
    except TypeError:  # websockets before 14 names it extra_headers
        return await websockets.connect(url, max_size=None, extra_headers=headers)
