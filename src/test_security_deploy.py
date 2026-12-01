#!/usr/bin/env python3
"""Tests for the scripts in deploy/: they run for real, with stand-ins for `tailscale` and `systemctl` first on PATH.

The stand-in tailscale hands out whatever certificate and key the test put in its directory; the stand-in systemctl
writes down how it was called. HOME has a space in it, so a missing quote in a script shows.
"""
import os
import pathlib
import shutil
import stat
import subprocess
import tempfile
import unittest

DEPLOY = pathlib.Path(__file__).resolve().parent.parent / "deploy"

TAILSCALE = """#!/bin/sh
stub=$(dirname "$0")
case "$1" in
status)
    [ -e "$stub/status.json" ] || { echo "tailscaled is not running" >&2; exit 1; }
    cat "$stub/status.json";;
cert)
    echo "$6" >> "$stub/cert-hosts"
    cp "$stub/cert.pem" "$3"
    [ ! -e "$stub/cert-fails" ] || { echo "the fetch broke off" >&2; exit 1; }
    cp "$stub/key.pem" "$5";;
esac
"""

SYSTEMCTL = """#!/bin/sh
stub=$(dirname "$0")
echo "$XDG_RUNTIME_DIR $*" >> "$stub/systemctl-calls"
[ ! -e "$stub/systemctl-fails" ] || exit 1
"""

SENDER = """import pathlib, sys
pathlib.Path(__file__).with_name("called").write_text(" ".join(sys.argv[1:]))
sys.exit(int(pathlib.Path(__file__).with_name("exit").read_text()))
"""


def mode(path):
    return stat.S_IMODE(os.stat(path).st_mode)


@unittest.skipUnless(os.name == "posix" and shutil.which("openssl") and DEPLOY.is_dir(),
                     "needs a POSIX shell, openssl and the deploy directory beside src")
class Deploy(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = pathlib.Path(tmp.name) / "home dir"
        self.stub = pathlib.Path(tmp.name) / "stub"
        self.tls = self.home / ".config" / "heliostat" / "tls"
        self.home.mkdir()
        self.stub.mkdir()
        for name, text in (("tailscale", TAILSCALE), ("systemctl", SYSTEMCTL)):
            (self.stub / name).write_text(text)
            os.chmod(self.stub / name, 0o755)
        (self.stub / "status.json").write_text('{"Self": {"DNSName": "desk.example.ts.net."}}')
        self.pairs = {}

    def pair(self, name):
        """A certificate and its key, made once per name."""
        if name not in self.pairs:
            cert, key = self.stub / f"{name}.crt", self.stub / f"{name}.key"
            subprocess.run(["openssl", "req", "-x509", "-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:P-256", "-nodes",
                            "-days", "2", "-subj", f"/CN={name}", "-keyout", str(key), "-out", str(cert)],
                           check=True, capture_output=True)
            self.pairs[name] = (cert.read_text(), key.read_text())
        return self.pairs[name]

    def offer(self, cert, key=None):
        """What the stand-in tailscale will hand out: the pair of that name, or one's certificate with another's key."""
        (self.stub / "cert.pem").write_text(self.pair(cert)[0])
        (self.stub / "key.pem").write_text(self.pair(key or cert)[1])

    def run_script(self, name):
        env = {"HOME": str(self.home), "PATH": f"{self.stub}{os.pathsep}{os.environ['PATH']}",
               "XDG_RUNTIME_DIR": "/run/user/test"}
        return subprocess.run(["sh", str(DEPLOY / name)], env=env, capture_output=True, text=True)

    def restarts(self):
        calls = self.stub / "systemctl-calls"
        return calls.read_text().splitlines() if calls.exists() else []

    def installed(self):
        return (self.tls / "tailnet.crt").read_text(), (self.tls / "tailnet.key").read_text()


class Certificate(Deploy):
    def test_the_first_fetch_installs_a_private_pair_and_restarts_the_sender(self):
        self.offer("first")
        done = self.run_script("heliostat-cert")
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(self.installed(), self.pair("first"))
        self.assertEqual(mode(self.tls / "tailnet.key"), 0o600)
        self.assertEqual(mode(self.tls), 0o700)
        self.assertEqual((self.stub / "cert-hosts").read_text().split(), ["desk.example.ts.net"])
        self.assertEqual(self.restarts(), ["/run/user/test --user try-restart heliostat"])
        self.assertEqual(sorted(p.name for p in self.tls.iterdir()), ["tailnet.crt", "tailnet.key"])

    def test_the_same_certificate_again_restarts_nothing(self):
        self.offer("first")
        self.run_script("heliostat-cert")
        done = self.run_script("heliostat-cert")
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(len(self.restarts()), 1)

    def test_a_renewed_certificate_replaces_the_old_and_restarts(self):
        self.offer("first")
        self.run_script("heliostat-cert")
        self.offer("renewed")
        done = self.run_script("heliostat-cert")
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(self.installed(), self.pair("renewed"))
        self.assertEqual(len(self.restarts()), 2)

    def test_a_fetch_that_breaks_off_leaves_the_pair_in_use_alone(self):
        self.offer("first")
        self.run_script("heliostat-cert")
        self.offer("renewed")
        (self.stub / "cert-fails").touch()      # the new certificate is written, its key is not
        done = self.run_script("heliostat-cert")
        self.assertNotEqual(done.returncode, 0)
        self.assertEqual(self.installed(), self.pair("first"))
        self.assertEqual(len(self.restarts()), 1)
        self.assertEqual(sorted(p.name for p in self.tls.iterdir()), ["tailnet.crt", "tailnet.key"])

    def test_a_certificate_with_the_wrong_key_is_not_installed(self):
        self.offer("first")
        self.run_script("heliostat-cert")
        self.offer("renewed", key="other")
        done = self.run_script("heliostat-cert")
        self.assertNotEqual(done.returncode, 0)
        self.assertEqual(self.installed(), self.pair("first"))
        self.assertEqual(len(self.restarts()), 1)

    def test_a_restart_that_failed_is_made_up_for_on_the_next_run(self):
        self.offer("first")
        self.run_script("heliostat-cert")
        self.offer("renewed")
        (self.stub / "systemctl-fails").touch()
        done = self.run_script("heliostat-cert")
        self.assertNotEqual(done.returncode, 0)
        self.assertEqual(self.installed(), self.pair("renewed"))
        (self.stub / "systemctl-fails").unlink()
        done = self.run_script("heliostat-cert")     # nothing new to fetch, but the sender still has the old one
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(len(self.restarts()), 3)
        done = self.run_script("heliostat-cert")
        self.assertEqual(len(self.restarts()), 3)

    def test_no_tailnet_name_stops_before_anything_is_written(self):
        for status in ('{"Self": {"DNSName": ""}}', '{"BackendState": "NeedsLogin"}', None):
            if status is None:
                (self.stub / "status.json").unlink()
            else:
                (self.stub / "status.json").write_text(status)
            done = self.run_script("heliostat-cert")
            self.assertNotEqual(done.returncode, 0, status)
            self.assertIn("heliostat-cert:", done.stderr)
            self.assertFalse(self.tls.exists())
            self.assertFalse((self.stub / "cert-hosts").exists())


class SetPassword(Deploy):
    def setUp(self):
        super().setUp()
        self.src = self.home / "heliostat" / "src"
        self.src.mkdir(parents=True)
        (self.src / "sender_ws.py").write_text(SENDER)

    def test_it_sets_the_password_then_restarts_the_sender(self):
        (self.src / "exit").write_text("0")
        done = self.run_script("heliostat-set-password")
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual((self.src / "called").read_text(), "--set-password")
        self.assertEqual(self.restarts(), [f"/run/user/{os.getuid()} --user restart heliostat"])

    def test_a_password_that_was_not_set_restarts_nothing(self):
        (self.src / "exit").write_text("1")
        done = self.run_script("heliostat-set-password")
        self.assertNotEqual(done.returncode, 0)
        self.assertEqual(self.restarts(), [])


if __name__ == "__main__":
    unittest.main()
