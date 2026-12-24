"""Read-only verifier contracts, using synthetic calls and private, disposable SQLite files."""
import hashlib
import json
from contextlib import closing
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import unittest

from shadow_verification import Journal, private_dir, receipt_info, verify


def fingerprint(value):
    raw = json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode()
    return hashlib.sha256(raw).hexdigest()


def call(run="run-a", task="task-a", mode="history", transport="cli"):
    # Two distinct attempts at the same check. Source IDs are sparse and clocks can tie.
    begin = dict(phase="begin", mode=mode, task=task, project="game", job="job-a",
                 run=run, stage="review", transport=transport, source_total=True)
    edges = [
        dict(phase="start", item="17", at=1, command="lint", basis="v1"),
        dict(phase="end", item="17", at=1, command="lint", basis="v1",
             status="failed", exit=2, output="failure"),
        dict(phase="start", item="83", at=2, command="lint", basis="v2"),
        dict(phase="end", item="83", at=3, command="lint", basis="v2",
             status="completed", exit=0, output="success"),
    ]
    receipt = dict(reported="pass", sha256="bytes-A", size=61, findings=["a", "b"], resolutions=["c"])
    reference = dict(status="completed", decision="pass", expected_commands=2, expected_failed=1,
                     expected_unknown=0, receipt_sha256="bytes-A", findings=["a", "b"], resolutions=["c"],
                     checkpoint=True, checkpoints={"17": ["lint", 2, "failure"], "83": ["lint", 0, "success"]})
    return [begin] + edges + [
        dict(phase="output", receipt=receipt, exit_code=0),
        dict(phase="finish", scope=fingerprint(begin), status="completed", reference=reference),
    ]


class VerifyTests(unittest.TestCase):
    def check(self, events):
        result = verify(tuple(json.dumps(row) for row in events))
        self.assertEqual(result["authority"], "none")
        return result

    def test_retry_and_original_failure_survive_reordering_and_duplicates(self):
        events = call()
        original = self.check(events)
        self.assertEqual(original["evidence"], "incomplete")
        self.assertEqual(original["issues"], [])
        self.assertIn("historical_source_partial", original["gaps"])
        self.assertEqual(original["observed"], "pass")
        self.assertEqual((original["edges"], original["commands"], original["failed"]), (4, 2, 1))
        self.assertEqual((original["findings"], original["resolutions"]), (2, 1))
        self.assertEqual(self.check(events[::-1]), original)
        self.assertEqual(self.check(events[::2] + events[::-1] + events[1::2]), original)

    def test_missing_edge_or_whole_command_cannot_disappear(self):
        for omitted in ((1,), (2,), (3, 4)):
            with self.subTest(omitted=omitted):
                result = self.check([row for i, row in enumerate(call()) if i not in omitted])
                self.assertEqual(result["evidence"], "conflict")
                self.assertIn("commands_count_mismatch", result["issues"])
                self.assertIn("checkpoint_mismatch", result["issues"])
                if len(omitted) == 1:
                    self.assertIn("missing_edge", result["issues"])

    def test_changed_and_unavailable_evidence(self):
        for index, key, value, expected in [
            (2, "command", "another", "command_changed"),
            (2, "output", "changed", "checkpoint_mismatch"),
            (2, "at", 0, "reversed_clock"),
            (4, "basis", "v3", "basis_changed"),
            (4, "basis", None, "basis_unknown"),
            (4, "output", None, "output_unknown"),
            (4, "exit", False, "unknown_exit"),
            (2, "exit", None, "unknown_exit"),
            (-2, "receipt", {}, "missing_or_invalid_receipt"),
            (-1, "status", "failed", "terminal_mismatch"),
        ]:
            with self.subTest(expected=expected, value=value):
                events = call()
                events[index][key] = value
                result = self.check(events)
                self.assertIn(expected, result["issues"] + result["gaps"])
                self.assertNotEqual(result["evidence"], "consistent")
                if expected == "unknown_exit":
                    self.assertEqual(result["unknownExit"], 1)

    def test_receipt_digest_and_each_independent_list_must_match(self):
        for key, value, issue in [
            ("sha256", "bytes-B", "receipt_mismatch"),
            ("findings", ["a", "a"], "findings_mismatch"),
            ("resolutions", [], "resolutions_mismatch"),
            ("reported", "blocked", "decision_mismatch"),
        ]:
            with self.subTest(key=key):
                events = call()
                events[-2]["receipt"][key] = value
                self.assertIn(issue, self.check(events)["issues"])

    def test_whole_event_digest_checks_even_a_valid_clock_change(self):
        events = call()
        # Stable wire order is item first, then phase (end sorts before start).
        events[-1]["reference"]["edge_digest"] = fingerprint([events[i] for i in (2, 1, 4, 3)])
        self.assertEqual(self.check(events)["issues"], [])
        events[4]["at"] += 1
        self.assertIn("edge_digest_mismatch", self.check(events)["issues"])

    def test_foreign_identity_cannot_reuse_a_finish(self):
        for key in ("run", "task", "job", "project", "transport", "stage", "generation", "workspace", "plan"):
            with self.subTest(key=key):
                events = call()
                events[0][key] = "other"
                self.assertIn("scope_mismatch", self.check(events)["issues"])

    def test_foreign_tool_edge_does_not_inherit_matching_turn_and_output(self):
        for key, issue in (("thread", "foreign_turn"), ("turn", "foreign_turn"),
                           ("run", "foreign_run"), ("scope", "scope_mismatch")):
            with self.subTest(key=key):
                events = call(mode="live", transport="app-server")
                events[-2].update(thread="T", turn="A", turn_status="completed")
                events.append(dict(phase="identity", thread="T", turn="A"))
                events[4].update(thread="T", turn="A", run="run-a")
                self.assertEqual(self.check(events)["issues"], [])
                events[4][key] = "foreign"
                self.assertIn(issue, self.check(events)["issues"])

    def test_write_requires_both_edges_of_same_item_and_after_fingerprint(self):
        start = dict(phase="write_start", item="w1")
        end = dict(phase="write_end", item="w1", fingerprint="after")
        self.assertEqual(self.check(call() + [end, start])["issues"], [])
        for edges in ([end], [start], [start, dict(end, item="w2")]):
            with self.subTest(edges=edges):
                self.assertIn("missing_write_edge", self.check(call() + edges)["issues"])
        # No upstream gap flag. The verifier has to inspect the write itself.
        missing = dict(phase="write_end", item="w1")
        self.assertIn("write_fingerprint_unknown", self.check(call() + [start, missing])["gaps"])

    def test_same_name_adoptions_cannot_be_folded_or_replaced(self):
        events = call()
        events[-1]["reference"].update(adoptions=[["lint", "rejected"], ["lint", "adopted"]],
                                       checkpoint_digest="full")
        events.extend([dict(phase="adoptions", entries=[["lint", "rejected"], ["lint", "adopted"]]),
                       dict(phase="checkpoint", digest="full")])
        self.assertEqual(self.check(events)["issues"], [])
        events[-2]["entries"].pop(0)
        self.assertIn("adoption_mismatch", self.check(events)["issues"])
        events[-1]["digest"] = "changed"
        self.assertIn("checkpoint_mismatch", self.check(events)["issues"])

    def test_rejection_and_cancel_survive_successful_output_in_either_order(self):
        for marker, observed in [
            (dict(phase="disposition", decision="rejected"), "rejected"),
            (dict(phase="terminal", status="cancelled"), "cancelled"),
            (dict(phase="turn", status="canceled"), "cancelled"),
        ]:
            with self.subTest(marker=marker):
                for rows in ([marker] + call(), call() + [marker]):
                    result = self.check(rows)
                    self.assertEqual(result["reported"], "pass")
                    self.assertEqual(result["observed"], observed)
                    self.assertIn("decision_mismatch", result["issues"])

    def test_conflicting_same_identity_cannot_hide_cancellation_or_rejection(self):
        for pair, observed in [
            ([dict(phase="terminal", status=s) for s in ("completed", "cancelled")], "cancelled"),
            ([dict(phase="disposition", decision=s) for s in ("adopted", "rejected")], "rejected"),
            ([dict(phase="turn", status=s) for s in ("completed", "failed")], "failed"),
        ]:
            for rows in (pair, pair[::-1]):
                with self.subTest(rows=rows):
                    result = self.check(call() + rows)
                    self.assertIn("conflicting_event", result["issues"])
                    self.assertEqual(result["observed"], observed)
        events = call()
        self.assertIn("conflicting_event", self.check(events + [dict(events[4], exit=False)])["issues"])

    def test_unknown_source_or_absent_checkpoint_stays_incomplete(self):
        events = call()
        events[0].pop("source_total")
        events[-1]["scope"] = fingerprint(events[0])
        events[-1]["reference"] = {}
        result = self.check(events)
        self.assertEqual(result["evidence"], "incomplete")
        self.assertIn("source_total_unknown", result["gaps"])
        self.assertIn("no_checkpoint", result["gaps"])
        self.assertIn("unfinished", self.check(events[:-1])["gaps"])

    def test_live_terminal_never_decides_release(self):
        events = call(mode="live")
        self.assertIn("release_not_evaluated", self.check(events)["gaps"])
        events[-2]["exit_code"] = None
        self.assertIn("process_exit_unknown", self.check(events)["gaps"])
        events[-2]["exit_code"] = 3
        self.assertIn("process_failed", self.check(events)["issues"])
        events = call(mode="live", transport="app-server")
        events[-2].update(thread="T", turn="A", turn_status="completed")
        self.assertIn("unbound_turn", self.check(events)["gaps"])
        events.append(dict(phase="identity", thread="T", turn="B"))
        self.assertIn("foreign_turn", self.check(events)["issues"])


class JournalTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.directory = Path(tmp.name)

    def test_duplicates_are_idempotent_but_conflicts_are_retained_across_restart(self):
        events = call()
        conflict = dict(events[2], output="other")
        with closing(Journal(self.directory)) as db:
            self.assertEqual(db.append("run-a", events), 7)
            snapshot = db.freeze("run-a")
            self.assertTrue(db.save("run-a", snapshot, verify(snapshot[2])))
            self.assertEqual(db.append("run-a", events[::-1]), 0)
            self.assertEqual(db.freeze("run-a"), snapshot)
            self.assertEqual(db.latest("run-a"), verify(snapshot[2]))
            self.assertEqual(db.append("run-a", [conflict, conflict]), 1)
        with closing(Journal(self.directory, readonly=True)) as db:
            self.assertIsNone(db.latest("run-a"))
            rows = db.freeze("run-a")[2]
            self.assertCountEqual([json.loads(row) for row in rows], events + [conflict])
            self.assertIn("conflicting_event", verify(rows)["issues"])
            with self.assertRaises(sqlite3.OperationalError):
                db.append("run-a", [dict(phase="terminal")])

    def test_late_cancel_invalidates_only_its_run_and_stale_worker_cannot_publish(self):
        with closing(Journal(self.directory)) as worker, closing(Journal(self.directory)) as receiver:
            worker.append("run-a", call())
            old = worker.freeze("run-a")
            receiver.append("run-b", call("run-b", "task-b"))
            self.assertTrue(worker.save("run-a", old, verify(old[2])))
            self.assertFalse(worker.save("run-b", old, verify(old[2])))
            other = worker.freeze("run-b")
            self.assertTrue(worker.save("run-b", other, verify(other[2])))
            receiver.append("run-a", [dict(phase="terminal", status="cancelled")])
            self.assertFalse(worker.save("run-a", old, verify(old[2])))
            self.assertIsNone(worker.latest("run-a"))
            current = worker.freeze("run-a")
            self.assertTrue(worker.save("run-a", current, verify(current[2])))
            self.assertEqual(receiver.latest("run-a")["observed"], "cancelled")
            self.assertEqual(receiver.latest("run-b")["observed"], "pass")

    def test_process_exit_before_and_after_result_commit(self):
        # Exit a disposable child at the actual SQLite boundary. Reopen from disk in the parent.
        with closing(Journal(self.directory)) as db:
            db.append("run-a", call())
        script = """
import os, sys
from pathlib import Path
from shadow_verification import Journal, verify
db = Journal(Path(sys.argv[1]))
snap = db.freeze("run-a")
if sys.argv[2] == "before":
    def trace(sql):
        if sql.strip().upper() == "COMMIT":
            os._exit(71)
    db.db.set_trace_callback(trace)
if db.save("run-a", snap, verify(snap[2])):
    os._exit(72)
"""
        for when, code in (("before", 71), ("after", 72)):
            child = subprocess.run([sys.executable, "-B", "-c", script, str(self.directory), when],
                                   cwd=Path(__file__).resolve().parents[1], capture_output=True, timeout=10)
            self.assertEqual(child.returncode, code, child.stderr)
            with closing(Journal(self.directory)) as db:
                self.assertEqual(len(db.freeze("run-a")[2]), 7)
                if when == "before":
                    self.assertIsNone(db.latest("run-a"))
                else:
                    self.assertEqual(db.latest("run-a"), verify(db.freeze("run-a")[2]))
                    self.assertEqual(db.append("run-a", call()), 0)
                    self.assertEqual(db.db.execute("SELECT count(*) FROM results").fetchone()[0], 1)

    def test_corrupt_event_cannot_be_read_or_masked_by_saved_report(self):
        with closing(Journal(self.directory)) as db:
            db.append("run-a", call())
            snapshot = db.freeze("run-a")
            db.save("run-a", snapshot, verify(snapshot[2]))
            with db.db:
                db.db.execute("UPDATE events SET body='{}' WHERE seq=(SELECT min(seq) FROM events)")
            for read in (db.freeze, db.latest):
                with self.assertRaises(ValueError):
                    read("run-a")

    def test_bad_record_rolls_back_the_entire_append(self):
        with closing(Journal(self.directory)) as db:
            with self.assertRaises(ValueError):
                db.append("run-a", call() + [dict(phase="terminal", at=float("nan"))])
            self.assertEqual(db.runs(), [])
            self.assertEqual(db.append("run-a", call()), 7)

    def test_unreadable_database_is_not_silently_reinitialized(self):
        path = self.directory / "evidence.sqlite3"
        original = b"not a sqlite database" * 100
        path.write_bytes(original)
        path.chmod(0o600)
        with self.assertRaises(sqlite3.DatabaseError):
            with closing(Journal(self.directory)) as db:
                db.runs()
        self.assertEqual(path.read_bytes(), original)

    def test_deleted_interior_event_blocks_save_even_when_last_sequence_is_unchanged(self):
        with closing(Journal(self.directory)) as db:
            db.append("run-a", call())
            snapshot = db.freeze("run-a")
            with db.db:
                db.db.execute("DELETE FROM events WHERE seq=(SELECT min(seq)+1 FROM events)")
            self.assertEqual(db.freeze("run-a")[0], snapshot[0])
            self.assertFalse(db.save("run-a", snapshot, verify(snapshot[2])))
            self.assertIsNone(db.latest("run-a"))

    def test_valid_json_report_tampering_is_detected_on_reopen(self):
        with closing(Journal(self.directory)) as db:
            db.append("run-a", call())
            snapshot = db.freeze("run-a")
            report = verify(snapshot[2])
            self.assertTrue(db.save("run-a", snapshot, report))
            with db.db:
                db.db.execute("UPDATE results SET report=?", (json.dumps(dict(report, failed=0)),))
        with closing(Journal(self.directory, readonly=True)) as db:
            self.assertEqual(db.freeze("run-a"), snapshot)
            with self.assertRaises(ValueError):
                db.latest("run-a")

    def test_receipts_are_redacted_and_missing_requirements_stay_visible(self):
        path = self.directory / "receipt"
        for raw in (b"", b"{", b"[]", b'{"verdict":"pass","findings":"bad"}'):
            path.write_bytes(raw)
            self.assertNotIn("reported", receipt_info(path))
        raw = b'{"outcome":"ready_for_verification","external_chain_review":true,"findings":["private-note"]}'
        path.write_bytes(raw)
        info = receipt_info(path)
        self.assertEqual(info["sha256"], hashlib.sha256(raw).hexdigest())
        self.assertNotIn("private-note", json.dumps(info))
        events = call()
        events[-2]["receipt"] = info
        gaps = verify(tuple(json.dumps(row) for row in events))["gaps"]
        self.assertIn("manual_steps_missing", gaps)
        self.assertIn("external_authorization_unverified", gaps)

    def test_receipt_database_and_directory_symlinks_are_refused(self):
        sentinel = self.directory / "target"
        sentinel.write_bytes(b'{"verdict":"pass"}')
        sentinel.chmod(0o600)
        link = self.directory / "evidence.sqlite3"
        link.symlink_to(sentinel)
        with self.assertRaises((ValueError, OSError)):
            receipt_info(link)
        for readonly in (True, False):
            with self.assertRaises((ValueError, OSError)):
                Journal(self.directory, readonly=readonly)
        self.assertEqual(sentinel.read_bytes(), b'{"verdict":"pass"}')
        folder = self.directory / "linked"
        folder.symlink_to(self.directory, target_is_directory=True)
        with self.assertRaises(ValueError):
            private_dir(folder)
