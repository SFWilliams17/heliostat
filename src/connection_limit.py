"""The sender's web server, with a cap on connections and a deadline for the first request.

aiohttp has neither. A stranger who only reaches the port could open connections and say nothing: with the service's
1024 file descriptors used up the login page was unreachable, and the log filled with `Too many open files`
(1100 idle connections did it; 5000 wrote 395,000 log lines in 25 s). The owner would be locked out for as long as
the stranger held them.

The cap has to be where connections are accepted. With TLS, aiohttp's protocol sees a connection only after the
handshake, and a client that never starts one is never seen. So this module owns the listening socket, accepts each
connection itself, counts it, and only then hands it to aiohttp (`connect_accepted_socket`).

- A connection over the limit is closed at once. Limits: TOTAL_CONNECTIONS overall (256 of the 1024 descriptors, which
  leaves the capture, audio, input and the QUIC socket plenty) and PER_ADDRESS from one address.
- A connection that has not sent a complete request head within FIRST_REQUEST_SECONDS is closed, whether it never
  finished the TLS handshake, sent half a request line, or sent nothing. The same wait applies between requests on
  a connection that has not shown a valid session.
- Who is let in when the table is full. Behind Tailscale's userspace proxy, or on `--bind 127.0.0.1`, every client has
  the same address, so a per-address limit alone would let one stranger fill the table and shut the owner out. So a
  full table does not refuse a newcomer: it closes an idle connection that has not signed in, taking it from the
  address that holds the most, the oldest first. A connection whose request carried a valid session is never
  closed that way. The owner's new connection is thus let in, and it is safe from the moment its first request
  arrives.
  This cannot protect an owner whose first request is slower than the stranger's new connections: the owner's
  connection is the youngest, and it is closed after TOTAL_CONNECTIONS newer ones have come. At one address, a
  stranger who opens about 800 connections a second can still keep the owner out. Nothing at accept time tells the
  owner from the stranger before the first request.
- A request that has begun gets REQUEST_SECONDS to finish (a body sent a byte at a time otherwise holds a
  connection for ever). A WebSocket has no such limit.
- What is refused or closed is counted, and said once every REPORT_SECONDS with the counts, not once per connection.
  So are requests that are not HTTP (aiohttp logs each with a traceback); other errors are logged as before.
"""
import asyncio
import collections
import logging
import signal
import socket
import ssl
import time

from aiohttp import http_exceptions, web

TOTAL_CONNECTIONS = 256
PER_ADDRESS = 128           # half the table: a page needs under a dozen, so this only stops one address taking it all
FIRST_REQUEST_SECONDS = 10  # from accept to a complete request head, TLS handshake included
SIGNED_IN_IDLE_SECONDS = 120   # a signed-in browser's idle connection is kept this long
REQUEST_SECONDS = 30
REPORT_SECONDS = 10
BACKLOG = 256


class Conn:
    """One accepted connection, from accept until it is closed for any reason."""

    def __init__(self, limiter, address):
        self.limiter = limiter
        self.address = address
        self.born = time.monotonic()
        self.signed_in = False      # a request on it carried a valid session
        self.busy = False           # a request is being handled (a WebSocket counts for as long as it is open)
        self.counted = True
        self.transport = None       # once the handshake is done
        self.task = None            # until then: the task waiting for it
        self.timer = None

    def arm(self, seconds):
        self.disarm()
        self.timer = self.limiter.loop.call_later(seconds, self.expire)

    def disarm(self):
        if self.timer:
            self.timer.cancel()
            self.timer = None

    def expire(self):
        self.timer = None
        self.limiter.counts["closed: no complete request in time"] += 1
        self.close()

    def close(self):
        """Stop counting this connection and cut it, wherever it is."""
        self.release()
        if self.transport is not None:
            self.transport.abort()
        elif self.task is not None:
            self.task.cancel()

    def release(self):
        """Stop counting it (safe to call again)."""
        self.disarm()
        if self.counted:
            self.counted = False
            self.limiter.forget(self)

    def start_request(self, signed_in):
        self.busy = True
        self.signed_in = self.signed_in or signed_in
        self.disarm()

    def end_request(self):
        self.busy = False
        if self.counted:
            self.arm(SIGNED_IN_IDLE_SECONDS if self.signed_in else FIRST_REQUEST_SECONDS)


class Limiter:
    """The table of open connections."""

    def __init__(self, loop, total=TOTAL_CONNECTIONS, per_address=PER_ADDRESS):
        self.loop, self.total, self.per_address = loop, total, per_address
        self.conns = {}                         # Conn -> None, oldest first
        self.addresses = collections.Counter()
        self.by_transport = {}
        self.counts = collections.Counter()     # what has gone wrong since the last report

    def admit(self, address):
        """A new connection from this address: its Conn, or None if there is no room."""
        if self.addresses[address] >= self.per_address and not self._evict(address):
            self.counts["refused: too many from one address"] += 1
            return None
        if len(self.conns) >= self.total and not self._evict(None):
            self.counts["refused: table full"] += 1
            return None
        conn = Conn(self, address)
        self.conns[conn] = None
        self.addresses[address] += 1
        conn.arm(FIRST_REQUEST_SECONDS)
        return conn

    def _evict(self, address):
        """Close one idle connection that has not signed in; from this address, or else from the one holding the
        most. Returns whether there was one."""
        idle = collections.defaultdict(list)    # address -> its idle, not signed-in connections, oldest first
        for conn in self.conns:
            if not conn.signed_in and not conn.busy and (address is None or conn.address == address):
                idle[conn.address].append(conn)
        if not idle:
            return False
        victim = max(idle.values(), key=len)[0]
        self.counts["closed: idle, to make room"] += 1
        victim.close()
        return True

    def forget(self, conn):
        del self.conns[conn]
        self.addresses[conn.address] -= 1
        if not self.addresses[conn.address]:
            del self.addresses[conn.address]
        if conn.transport is not None:
            self.by_transport.pop(conn.transport, None)

    def report(self):
        """The line for what happened since the last one, or None."""
        counts, self.counts = self.counts, collections.Counter()
        if not counts:
            return None
        said = ", ".join(f"{name} {count}" for name, count in sorted(counts.items()))
        return f"connections: {said} (in the last {REPORT_SECONDS} s; {len(self.conns)} open)"


class CountBadRequests(logging.Filter):
    """Takes aiohttp's log record for a request that is not valid HTTP (a line too long, bad bytes) out of the log
    and counts it instead: a stranger can send these as fast as it can connect."""

    def __init__(self, counts):
        super().__init__()
        self.counts = counts

    def filter(self, record):
        error = record.exc_info[1] if record.exc_info else None
        if isinstance(error, http_exceptions.HttpProcessingError):
            self.counts["requests that are not HTTP"] += 1
            return False
        return True


class Tracked(asyncio.Protocol):
    """Passes everything to aiohttp's handler, and tells the Conn when the connection is made and when it ends."""

    def __init__(self, conn, inner):
        self.conn, self.inner, self.made = conn, inner, False

    def connection_made(self, transport):
        conn = self.conn
        if not conn.counted:    # closed to make room while the handshake finished
            transport.abort()
            return
        conn.transport, self.made = transport, True
        conn.limiter.by_transport[transport] = conn
        self.inner.connection_made(transport)

    def data_received(self, data):
        self.inner.data_received(data)

    def eof_received(self):
        return self.inner.eof_received()

    def connection_lost(self, exc):
        self.conn.release()
        if self.made:
            self.inner.connection_lost(exc)

    def pause_writing(self):
        self.inner.pause_writing()

    def resume_writing(self):
        self.inner.resume_writing()


def middleware(limiter, signed_in):
    """First in the chain: marks the connection as busy for each request, so that it is not closed to make room or
    for being idle, notes whether the request carries a valid session (signed_in(request)), and limits how long a
    request may take."""
    @web.middleware
    async def track(request, handler):
        conn = limiter.by_transport.get(request.transport)
        if conn is not None:
            conn.start_request(signed_in(request))
        try:
            if request.path == "/ws" or request.headers.get("Upgrade", "").lower() == "websocket":
                return await handler(request)
            try:
                async with asyncio.timeout(REQUEST_SECONDS):
                    return await handler(request)
            except TimeoutError:
                limiter.counts["closed: request too slow"] += 1
                if request.transport is not None:
                    request.transport.abort()
                return web.Response(status=408)
        finally:
            if conn is not None:
                conn.end_request()
    return track


def listening_socket(host, port):
    family, _type, _proto, _name, address = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM,
                                                               flags=socket.AI_PASSIVE)[0]
    sock = socket.create_server(address, family=family, backlog=BACKLOG)
    sock.setblocking(False)
    return sock


async def serve(app, host, port, ssl_context, signed_in, announce=None, stop=None, total=TOTAL_CONNECTIONS,
                per_address=PER_ADDRESS):
    """Run the app until `stop` is set (SIGINT or SIGTERM, when none is given). Instead of web.run_app."""
    loop = asyncio.get_running_loop()
    limiter = Limiter(loop, total, per_address)
    app["connections"] = limiter
    app.middlewares.insert(0, middleware(limiter, signed_in))
    listener = listening_socket(host, port)
    runner = web.AppRunner(app, shutdown_timeout=5)
    try:
        await runner.setup()    # also runs the app's on_startup hooks
    except BaseException:
        listener.close()
        raise
    if stop is None:
        stop = asyncio.Event()
        for name in (signal.SIGINT, signal.SIGTERM):
            loop.add_signal_handler(name, stop.set)
    tasks = set()
    quiet = CountBadRequests(limiter.counts)
    logging.getLogger("aiohttp.server").addFilter(quiet)

    async def connect(sock, conn):
        try:
            await loop.connect_accepted_socket(lambda: Tracked(conn, runner.server()), sock, ssl=ssl_context,
                                               ssl_handshake_timeout=FIRST_REQUEST_SECONDS if ssl_context else None)
        except asyncio.CancelledError:
            conn.release()
            raise
        except Exception as error:     # a failed handshake: a scanner, or a client that does not trust the certificate
            limiter.counts[f"handshake failed: {type(error).__name__}"] += 1
            conn.release()
            sock.close()

    async def accept():
        while True:
            await asyncio.sleep(0)      # sock_accept does not yield while connections are waiting; let others run
            try:
                sock, (address, *_rest) = await loop.sock_accept(listener)
            except OSError as error:    # out of descriptors, or a client that left before it was accepted
                limiter.counts[f"accept failed: {error.strerror}"] += 1
                await asyncio.sleep(0.05)
                continue
            conn = limiter.admit(address)
            if conn is None:
                sock.close()
                continue
            conn.task = task = loop.create_task(connect(sock, conn))
            tasks.add(task)
            task.add_done_callback(tasks.discard)
            # A task cancelled before its first step never runs connect(), and nothing else would close the socket.
            task.add_done_callback(lambda done, sock=sock: done.cancelled() and sock.close())

    async def report():
        while True:
            await asyncio.sleep(REPORT_SECONDS)
            line = limiter.report()
            if line:
                print(line, flush=True)

    background = [loop.create_task(accept()), loop.create_task(report())]
    try:
        if announce:
            announce(listener.getsockname()[1])
        await stop.wait()
    finally:
        logging.getLogger("aiohttp.server").removeFilter(quiet)
        for task in background:
            task.cancel()
        listener.close()
        for task in list(tasks):    # handshakes that have not finished
            task.cancel()
        await runner.cleanup()      # the app's on_shutdown hooks (they close the viewers), then idle connections
        for conn in list(limiter.conns):
            conn.close()
        await asyncio.gather(*background, *tasks, return_exceptions=True)
        line = limiter.report()
        if line:
            print(line, flush=True)
