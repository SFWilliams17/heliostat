#!/usr/bin/env python3
"""Hold many connections to a running sender and see whether its owner can still get in.

Needs only the address and port, as a stranger would. The owner is simulated: the script signs in once before the
flood (with --password), then every --probe-every seconds while the flood is held it opens a new connection for the
login page and a new one for the WebSocket, with the session cookie, and times both.

    python3 connection_flood.py --port 18082 --password 'a test password' --count 5000 --mode idle

Modes (what each flood connection does):
    idle        TCP connect and nothing else
    tls         connect and finish the TLS handshake, then nothing
    loris       finish TLS, send half a request line, then nothing
    trickle     finish TLS, send half a request line and one more byte every 2 s
--churn makes each connection reopen when the sender closes it, so the flood is held for the whole time.
--sources lists extra local addresses to connect from (127.0.0.2 and so on work on a Linux loopback); the default is
one address, which is also what a sender behind Tailscale's proxy or on --bind 127.0.0.1 sees for everyone.
Raises its own file descriptor limit. Prints one summary; run the sender's log through `wc -l` beside it.
"""
import argparse
import asyncio
import collections
import resource
import ssl
import time

import aiohttp


async def flood_one(args, index, results, stop_at):
    """One flood connection; with --churn it opens another as soon as the sender closes it."""
    while True:
        await flood_connection(args, index, results, stop_at)
        if not args.churn or time.monotonic() >= stop_at:
            return
        await asyncio.sleep(args.churn_delay)


async def flood_connection(args, index, results, stop_at):
    source = args.sources[index % len(args.sources)]
    context = None
    if args.mode != "idle" and not args.http:
        context = ssl.create_default_context()
        context.check_hostname = False
        context.verify_mode = ssl.CERT_NONE
    started = time.monotonic()
    try:
        async with args.gate:
            reader, writer = await asyncio.wait_for(
                asyncio.open_connection(args.host, args.port, ssl=context, local_addr=(source, 0)), 30)
        if args.mode in ("loris", "trickle"):
            writer.write(b"GET /lo")
            await writer.drain()
        results["connected"] += 1
        while time.monotonic() < stop_at:
            try:
                data = await asyncio.wait_for(reader.read(1), 2 if args.mode == "trickle" else 1)
            except asyncio.TimeoutError:
                if args.mode == "trickle":
                    writer.write(b"x")
                    await writer.drain()
                continue
            if not data:
                results["closed by the sender"] += 1
                results["seconds before it closed (sum)"] += time.monotonic() - started
                break
        else:
            results["still open at the end"] += 1
        writer.close()
    except (OSError, asyncio.TimeoutError, ssl.SSLError, ConnectionError) as error:
        results["failed: " + type(error).__name__] += 1


async def probe_owner(args, cookie, results):
    """What the owner sees: the login page on a new connection, and a WebSocket on another new one."""
    base = f"{'http' if args.http else 'https'}://{args.host}:{args.port}"
    out = {}
    for name, start in (("login", "GET"), ("ws", "WS")):
        began = time.monotonic()
        try:
            connector = aiohttp.TCPConnector(force_close=True, ssl=False, local_addr=(args.owner_source, 0))
            async with aiohttp.ClientSession(connector=connector, timeout=aiohttp.ClientTimeout(total=8)) as client:
                if start == "GET":
                    async with client.get(base + "/login") as response:
                        await response.read()
                        out[name] = response.status == 200
                else:
                    headers = {"Cookie": cookie, "Origin": base}
                    async with client.ws_connect(base + "/ws?codecs=h264", headers=headers) as ws:
                        out[name] = not ws.closed
        except Exception as error:
            out[name] = f"{type(error).__name__}: {str(error)[:70]}"
        out[name + "_ms"] = round((time.monotonic() - began) * 1000)
    results.append(out)


async def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, required=True)
    parser.add_argument("--password", required=True)
    parser.add_argument("--count", type=int, default=1100)
    parser.add_argument("--mode", choices=["idle", "tls", "loris", "trickle"], default="idle")
    parser.add_argument("--http", action="store_true", help="the sender runs with --insecure-http")
    parser.add_argument("--churn", action="store_true", help="open a new connection whenever one is closed")
    parser.add_argument("--churn-delay", type=float, default=0.05, help="seconds before a closed connection reopens")
    parser.add_argument("--hold", type=float, default=25, help="seconds to hold the flood")
    parser.add_argument("--probe-every", type=float, default=3)
    parser.add_argument("--sources", default="127.0.0.1", help="comma-separated local addresses to connect from")
    parser.add_argument("--owner-source", default="127.0.0.1", help="the owner's address")
    parser.add_argument("--concurrency", type=int, default=300, help="connection attempts at once")
    args = parser.parse_args()
    args.sources = args.sources.split(",")
    args.gate = asyncio.Semaphore(args.concurrency)
    hard = resource.getrlimit(resource.RLIMIT_NOFILE)[1]
    resource.setrlimit(resource.RLIMIT_NOFILE, (min(hard, args.count + 500), hard))

    base = f"{'http' if args.http else 'https'}://{args.host}:{args.port}"
    connector = aiohttp.TCPConnector(force_close=True, ssl=False, local_addr=(args.owner_source, 0))
    async with aiohttp.ClientSession(connector=connector) as client:
        async with client.post(base + "/login", data={"password": args.password}, allow_redirects=False) as response:
            cookie = next((f"{k}={m.value}" for k, m in response.cookies.items() if k == "heliostat_session"), None)
    if not cookie:
        raise SystemExit("could not sign in before the flood: wrong --password?")

    results, probes = collections.Counter(), []
    stop_at = time.monotonic() + args.hold
    flood = [asyncio.create_task(flood_one(args, i, results, stop_at)) for i in range(args.count)]
    await asyncio.sleep(1.5)
    while time.monotonic() < stop_at - 1:
        await probe_owner(args, cookie, probes)
        await asyncio.sleep(args.probe_every)
    await asyncio.gather(*flood)

    print(f"flood: {args.count} x {args.mode} from {len(args.sources)} address(es), held {args.hold:g} s")
    for name, count in sorted(results.items()):
        if name.startswith("seconds"):
            continue
        print(f"  {name}: {count}")
    closed = results["closed by the sender"]
    if closed:
        print(f"  mean time before the sender closed one: {results['seconds before it closed (sum)'] / closed:.1f} s")
    ok = sum(1 for p in probes if p["login"] is True and p["ws"] is True)
    print(f"owner probes: {ok} of {len(probes)} got both the login page and a WebSocket")
    for p in probes:
        print(f"  login {p['login']} {p['login_ms']} ms, ws {p['ws']} {p['ws_ms']} ms")


if __name__ == "__main__":
    asyncio.run(main())
