#!/usr/bin/env python3
"""Offline regression tests: never open the installed coordinator or its state.

Run: python3 -I -B test_regressions.py
"""
import importlib.util
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location("candidate_coord", str(HERE / "zp9_coord_daemon.py"))
coord = importlib.util.module_from_spec(spec)
spec.loader.exec_module(coord)


class LeaseTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.db = str(Path(self.tmp.name) / "coordination.db")
        self.shared = str(Path(self.tmp.name) / "exports")
        self.now = 1000
        self.clock = patch.object(coord, "now_ts", side_effect=lambda: self.now)
        self.clock.start()
        self.addCleanup(self.clock.stop)
        self.assertTrue(self.call("init")["ok"])
        start = self.call("baton-take", actor="lead", expect_epoch=1, lease=10)
        self.assertTrue(start["ok"])
        self.epoch = start["epoch"]
        self.assertTrue(self.upsert("IN_PROGRESS")["ok"])
        self.assertTrue(self.acquire()["ok"])

    def call(self, cmd, **kw):
        return coord.handle_request(self.db, self.shared, {"cmd": cmd, "args": kw}, os.geteuid())

    def upsert(self, status, **overrides):
        args = dict(id="demo", project="demo", title="Synthetic task", status=status,
                    actor="lead", epoch=self.epoch, owner="builder", qa="reviewer")
        args.update(overrides)
        return self.call("task-upsert", **args)

    def acquire(self, actor="builder", **kw):
        return self.call("lock-acquire", key="r", type="resource", actor=actor, lease=10, **kw)

    def business(self):
        db = sqlite3.connect(self.db)
        try:
            return {t: db.execute("SELECT * FROM "+t+" ORDER BY 1").fetchall()
                    for t in ("baton", "locks", "tasks", "agents")}
        finally:
            db.close()

    def refusal(self, fn, code, target):
        before = self.business()
        response = fn()
        self.assertFalse(response["ok"])
        self.assertEqual(response["error"], code)
        self.assertEqual(before, self.business())
        db = sqlite3.connect(self.db)
        try:
            row = db.execute("SELECT ok, target, detail FROM audit_log ORDER BY id DESC LIMIT 1").fetchone()
            self.assertEqual(row, (0, target, code))
        finally:
            db.close()

    def test_task_done_at_expiry_and_after_without_takeover(self):
        for moment in (1010, 1011):
            self.now = moment
            self.refusal(lambda: self.upsert("DONE"), "BATON_LEASE_EXPIRED", "demo")

    def test_expiry_also_blocks_nonterminal_task_change_and_checkpoint(self):
        self.now = 1010
        self.refusal(lambda: self.upsert("REVIEW"), "BATON_LEASE_EXPIRED", "demo")
        self.refusal(lambda: self.call("checkpoint", id="demo", actor="builder", text="late"),
                     "BATON_LEASE_EXPIRED", "demo")

    def test_expired_baton_cannot_renew_before_takeover(self):
        for moment in (1010, 1011):
            self.now = moment
            self.refusal(lambda: self.call("baton-heartbeat", actor="lead", epoch=self.epoch,
                                           checkpoint="late", lease=15),
                         "BATON_LEASE_EXPIRED", "baton")

    def test_expired_lock_cannot_renew_or_be_released_normally(self):
        for moment in (1010, 1011):
            self.now = moment
            self.refusal(lambda: self.call("lock-heartbeat", key="r", actor="builder", lease=10),
                         "LOCK_LEASE_EXPIRED", "r")
            self.refusal(lambda: self.call("lock-release", key="r", actor="builder"),
                         "LOCK_LEASE_EXPIRED", "r")

    def test_last_live_second_allows_renewal_and_task_done(self):
        self.now = 1009
        self.assertTrue(self.upsert("DONE")["ok"])
        self.assertTrue(self.call("baton-heartbeat", actor="lead", epoch=self.epoch, lease=10)["ok"])
        self.assertTrue(self.call("lock-heartbeat", key="r", actor="builder", lease=10)["ok"])
        self.now = 1010
        self.assertTrue(self.upsert("REVIEW")["ok"])
        self.assertEqual(self.call("lock-heartbeat", key="r", actor="other", lease=10)["error"], "NOT_LOCK_OWNER")
        self.assertTrue(self.call("lock-release", key="r", actor="builder")["ok"])

    def test_explicit_takeover_fences_old_epoch_and_resumes_work(self):
        self.now = 1011
        receipt = self.call("baton-take", actor="newlead", expect_epoch=self.epoch, lease=10)
        self.assertEqual(receipt["epoch"], self.epoch+1)
        self.assertEqual(self.upsert("DONE")["error"], "STALE_EPOCH")
        self.assertTrue(self.upsert("DONE", epoch=receipt["epoch"], actor="newlead")["ok"])
        self.assertTrue(self.call("checkpoint", id="demo", actor="builder", text="resumed")["ok"])

    def test_explicit_reclaim_same_or_different_owner(self):
        self.now = 1010
        self.assertTrue(self.acquire()["reclaimed_expired"])
        self.now = 1021
        self.assertTrue(self.acquire(actor="other")["reclaimed_expired"])
        self.assertEqual(self.call("lock-heartbeat", key="r", actor="builder", lease=10)["error"], "NOT_LOCK_OWNER")

    def test_epoch_bound_and_independent_lock_claims(self):
        self.now = 1010
        self.refusal(lambda: self.acquire(epoch=self.epoch), "BATON_LEASE_EXPIRED", "r")
        self.assertTrue(self.call("lock-release", key="r", actor="lead", force=True)["released"])
        self.assertTrue(self.acquire()["ok"])

    def test_clock_sampled_after_actual_sqlite_write_transaction(self):
        self.now = 1009
        real = coord.connect
        outer = self

        class Connection:
            def __init__(self, conn):
                self.conn = conn
                self.begins = 0

            def __getattr__(self, key):
                return getattr(self.conn, key)

            def execute(self, sql, *args):
                result = self.conn.execute(sql, *args)
                if sql == "BEGIN IMMEDIATE":
                    self.begins += 1
                    if self.begins == 2:  # after schema initialization, inside mutation txn
                        outer.now = 1010
                return result

        with patch.object(coord, "connect", side_effect=lambda *a: Connection(real(*a))):
            self.refusal(lambda: self.upsert("DONE"), "BATON_LEASE_EXPIRED", "demo")


class SocketTests(unittest.TestCase):
    def assert_unavailable(self, args):
        p = subprocess.run([sys.executable, "-I", "-B"] + args, capture_output=True,
                           text=True, timeout=12)
        self.assertEqual(p.returncode, 3)
        self.assertEqual(p.stderr, "")
        self.assertNotIn("DO_NOT_ECHO", p.stdout)
        self.assertNotIn("Traceback", p.stdout)
        val = json.loads(p.stdout)
        self.assertFalse(val["ok"])
        self.assertEqual(val["error"], "SERVICE_UNAVAILABLE")

    def test_socket_creation_denied_returns_clean_cli_result(self):
        # Some test environments deny socket creation itself rather than connect().
        scenario = (
            "import runpy,sys,socket; from unittest.mock import patch; "
            "tool=sys.argv[1]; sys.argv=[tool,'--socket','DO_NOT_ECHO','status']; "
            "ctx=patch.object(socket,'socket',side_effect=PermissionError('DO_NOT_ECHO')); "
            "ctx.start(); runpy.run_path(tool,run_name='__main__')"
        )
        self.assert_unavailable(["-c", scenario, str(HERE / "zp9-coord")])

    def test_missing_socket_returns_clean_cli_result(self):
        with tempfile.TemporaryDirectory() as scratch:
            self.assert_unavailable([str(HERE / "zp9-coord"), "--socket",
                                     str(Path(scratch) / "DO_NOT_ECHO"), "status"])



class StartupTests(unittest.TestCase):
    """Startup diagnostics must not dump local pathnames or child stderr."""
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="zp9-startup-")
        self.addCleanup(self.tmp.cleanup)
        self.state = Path(self.tmp.name) / "DO_NOT_ECHO"
        self.daemon = str(HERE / "zp9_coord_daemon.py")

    def assert_diagnostic(self, args, message, code=2):
        result = subprocess.run([sys.executable, "-I", "-B"] + args,
                                capture_output=True, text=True, timeout=12)
        self.assertEqual(result.returncode, code, result.stderr)
        self.assertIn(message, result.stderr)
        self.assertNotIn("Traceback", result.stderr)
        self.assertNotIn("DO_NOT_ECHO", result.stderr)
        self.assertEqual(result.stdout, "")

    def test_non_directory_parent(self):
        self.state.write_text("keep")
        self.assert_diagnostic([self.daemon, "--state-dir", str(self.state / "child")],
                               "cannot prepare state directory")
        self.assertEqual(self.state.read_text(), "keep")

    def test_invalid_marker_encoding(self):
        self.state.mkdir(mode=0o700)
        marker = self.state / ".zp9-coord-state-v1"
        marker.write_bytes(b"\xff")
        self.assert_diagnostic([self.daemon, "--state-dir", str(self.state)],
                               "invalid state directory marker")
        self.assertEqual(marker.read_bytes(), b"\xff")
        self.assertFalse((self.state / "coordination.db").exists())

    def test_socket_creation_denied(self):
        self.state.mkdir(mode=0o700)
        scenario = (
            "import runpy,sys,socket; from unittest.mock import patch; "
            "tool=sys.argv[1]; sys.argv=[tool,'--state-dir',sys.argv[2]]; "
            "ctx=patch.object(socket,'socket',side_effect=PermissionError('DO_NOT_ECHO')); "
            "ctx.start(); runpy.run_path(tool,run_name='__main__')"
        )
        self.assert_diagnostic(["-c", scenario, self.daemon, str(self.state)],
                               "cannot create or bind Unix socket")
        self.assertFalse((self.state / "coordination.db").exists())
        self.assertFalse((self.state / "coord.sock").exists())

    def test_existing_socket_path_not_replaced(self):
        self.state.mkdir(mode=0o700)
        (self.state / ".zp9-coord-state-v1").write_text("zp9-coord-v1\n")
        existing = self.state / "coord.sock"
        existing.write_text("keep")
        self.assert_diagnostic([self.daemon, "--state-dir", str(self.state)],
                               "socket path already exists")
        self.assertEqual(existing.read_text(), "keep")
        self.assertFalse((self.state / "coordination.db").exists())

    def test_self_test_reports_early_daemon_exit(self):
        fake = self.state.with_suffix(".py")
        fake.write_text("import sys\nprint('DO_NOT_ECHO', file=sys.stderr)\nsys.exit(2)\n")
        self.assert_diagnostic([str(HERE / "zp9-coord"), "--daemon-bin", str(fake), "self-test"],
                               "self-test daemon exited before socket was ready", code=1)

    def test_self_test_reports_startup_timeout(self):
        fake = self.state.with_suffix(".py")
        fake.write_text("import time\ntime.sleep(60)\n")
        self.assert_diagnostic([str(HERE / "zp9-coord"), "--daemon-bin", str(fake), "self-test"],
                               "self-test daemon socket not ready", code=1)


if __name__ == "__main__":
    if os.getuid() == 0 or os.getuid() != os.geteuid():
        raise SystemExit("Run the regression suite as an ordinary Linux user.")
    unittest.main(verbosity=2)
