"""Screen capture on GNOME through Mutter's ScreenCast D-Bus interface.

Returns a PipeWire node that carries the monitor's frames. This path asks no permission dialog, so it suits a
headless test desktop. The desktop portal is the path for a real user session.
"""
import json
import subprocess

from gi.repository import Gio, GLib

SCREENCAST = "org.gnome.Mutter.ScreenCast"
DISPLAY_CONFIG = "org.gnome.Mutter.DisplayConfig"
CURSOR_HIDDEN, CURSOR_EMBEDDED, CURSOR_METADATA = 0, 1, 2


def node_serial(node_id):
    """PipeWire's session manager links by a node's serial number, not by the id Mutter announces."""
    dump = json.loads(subprocess.run(["pw-dump"], capture_output=True, text=True, check=True).stdout)
    for entry in dump:
        if entry.get("id") == node_id:
            return int(entry["info"]["props"]["object.serial"])
    raise RuntimeError(f"PipeWire node {node_id} not found")


class MutterCapture:
    def __init__(self):
        self.bus = Gio.bus_get_sync(Gio.BusType.SESSION, None)
        self.session_path = None

    def _call(self, name, path, iface, method, args=None, timeout_ms=5000):
        return self.bus.call_sync(name, path, iface, method, args, None, Gio.DBusCallFlags.NONE, timeout_ms, None)

    def first_connector(self):
        state = self._call(DISPLAY_CONFIG, "/org/gnome/Mutter/DisplayConfig", DISPLAY_CONFIG, "GetCurrentState")
        _serial, monitors, _logical, _props = state.unpack()
        return monitors[0][0][0]

    def start(self, cursor_mode=CURSOR_EMBEDDED):
        """Start capturing the first monitor. Returns its PipeWire node id."""
        connector = self.first_connector()
        (self.session_path,) = self._call(
            SCREENCAST, "/org/gnome/Mutter/ScreenCast", SCREENCAST, "CreateSession",
            GLib.Variant("(a{sv})", ({},)),
        ).unpack()
        (stream_path,) = self._call(
            SCREENCAST, self.session_path, SCREENCAST + ".Session", "RecordMonitor",
            GLib.Variant("(sa{sv})", (connector, {"cursor-mode": GLib.Variant("u", cursor_mode)})),
        ).unpack()

        loop = GLib.MainLoop()
        found = {}

        def on_added(_bus, _sender, _path, _iface, _signal, params):
            (found["node"],) = params.unpack()
            loop.quit()

        sub = self.bus.signal_subscribe(
            SCREENCAST, SCREENCAST + ".Stream", "PipeWireStreamAdded", stream_path, None,
            Gio.DBusSignalFlags.NONE, on_added,
        )
        try:
            self._call(SCREENCAST, self.session_path, SCREENCAST + ".Session", "Start")
            GLib.timeout_add_seconds(10, loop.quit)
            loop.run()
        finally:
            self.bus.signal_unsubscribe(sub)
        if "node" not in found:
            raise RuntimeError("Mutter did not announce a PipeWire stream")
        return found["node"], connector

    def stop(self):
        if self.session_path:
            try:
                self._call(SCREENCAST, self.session_path, SCREENCAST + ".Session", "Stop")
            except GLib.Error:
                pass
            self.session_path = None


if __name__ == "__main__":
    capture = MutterCapture()
    print("node, connector:", capture.start())
    capture.stop()
