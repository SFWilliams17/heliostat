"""Screen capture through the desktop portal (org.freedesktop.portal.ScreenCast).

This is the standard route on Hyprland (xdg-desktop-portal-hyprland), and also works on GNOME and KDE. The portal
hands back a PipeWire connection (a file descriptor) and the stream's serial number; `pipewiresrc` reads frames from
them. Which screen is shared is decided by the portal's picker. On a headless desktop with nobody to answer it, set
xdg-desktop-portal-hyprland's `custom_picker_binary` to a script that picks the first screen.
"""
import itertools
import os

from gi.repository import Gio, GLib

PORTAL = "org.freedesktop.portal.Desktop"
PATH = "/org/freedesktop/portal/desktop"
SCREENCAST = "org.freedesktop.portal.ScreenCast"
SOURCE_MONITOR = 1
CURSOR_HIDDEN, CURSOR_EMBEDDED, CURSOR_METADATA = 1, 2, 4

# WirePlumber 0.5.8 only finds a portal stream for pipewiresrc when the stream says what it is.
STREAM_PROPERTIES = "props,media.type=Video,media.category=Capture,media.role=Screen"

_tokens = itertools.count(1)


class PortalError(RuntimeError):
    pass


class PortalCapture:
    def __init__(self):
        # The session lives as long as this connection, so keep it open while capturing.
        self.bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
        self.sender = self.bus.get_unique_name()[1:].replace(".", "_")
        self.session = None
        self.fd = None

    def _request(self, method, build_args, timeout_s=20):
        token = f"heliostat{next(_tokens)}"
        request_path = f"{PATH}/request/{self.sender}/{token}"
        loop = GLib.MainContext.new()
        outcome = {}

        def on_response(_bus, _sender, _path, _iface, _signal, params):
            outcome["code"], outcome["results"] = params.unpack()

        def on_timeout(_data=None):
            outcome["late"] = True
            return False

        loop.push_thread_default()
        try:
            sub = self.bus.signal_subscribe(PORTAL, "org.freedesktop.portal.Request", "Response", request_path,
                                            None, Gio.DBusSignalFlags.NONE, on_response)
            try:
                self.bus.call_sync(PORTAL, PATH, SCREENCAST, method, build_args(token), None,
                                   Gio.DBusCallFlags.NONE, -1, None)
                # iteration(True) sleeps until something on this context fires, so the time limit has to be a
                # source on it too: a check of the clock between iterations is never reached if no answer comes.
                timer = GLib.timeout_source_new(int(timeout_s * 1000))
                timer.set_callback(on_timeout)
                timer.attach(loop)
                while "code" not in outcome and "late" not in outcome:
                    loop.iteration(True)
                timer.destroy()
            finally:
                self.bus.signal_unsubscribe(sub)
        finally:
            loop.pop_thread_default()
        if "code" not in outcome:
            try:  # withdraw the request, so a picker left on the screen goes away
                self.bus.call_sync(PORTAL, request_path, "org.freedesktop.portal.Request", "Close", None, None,
                                   Gio.DBusCallFlags.NONE, 2000, None)
            except GLib.Error:
                pass
            raise PortalError(f"{method}: no answer from the portal in {timeout_s:g} s")
        if outcome["code"] != 0:
            raise PortalError(f"{method}: portal answered code {outcome['code']} (1 = refused, 2 = failed)")
        return outcome["results"]

    def start(self, cursor_mode=CURSOR_EMBEDDED):
        """Start sharing the first screen. Returns (pipewire_fd, stream_serial, size)."""
        results = self._request("CreateSession", lambda t: GLib.Variant("(a{sv})", ({
            "handle_token": GLib.Variant("s", t),
            "session_handle_token": GLib.Variant("s", f"heliostat_session{t}"),
        },)))
        self.session = results["session_handle"]
        self._request("SelectSources", lambda t: GLib.Variant("(oa{sv})", (self.session, {
            "handle_token": GLib.Variant("s", t),
            "types": GLib.Variant("u", SOURCE_MONITOR),
            "multiple": GLib.Variant("b", False),
            "cursor_mode": GLib.Variant("u", cursor_mode),
        })))
        results = self._request("Start", lambda t: GLib.Variant("(osa{sv})", (self.session, "", {
            "handle_token": GLib.Variant("s", t),
        })))
        streams = results.get("streams") or []
        if not streams:
            raise PortalError("Start: the portal returned no streams")
        node, props = streams[0]

        reply, fd_list = self.bus.call_with_unix_fd_list_sync(
            PORTAL, PATH, SCREENCAST, "OpenPipeWireRemote",
            GLib.Variant("(oa{sv})", (self.session, {})), GLib.VariantType("(h)"),
            Gio.DBusCallFlags.NONE, -1, None, None)
        self.fd = fd_list.get(reply.unpack()[0])
        serial = props.get("pipewire-serial", node)
        return self.fd, serial, props.get("size")

    def stop(self):
        if self.session:
            try:
                self.bus.call_sync(PORTAL, self.session, "org.freedesktop.portal.Session", "Close", None, None,
                                   Gio.DBusCallFlags.NONE, 2000, None)
            except GLib.Error:
                pass
            self.session = None
        if self.fd is not None:
            # pipewiresrc works on its own copy of the descriptor; this one is ours to close.
            try:
                os.close(self.fd)
            except OSError:
                pass
            self.fd = None


if __name__ == "__main__":
    capture = PortalCapture()
    print("fd, serial, size:", capture.start())
    capture.stop()
