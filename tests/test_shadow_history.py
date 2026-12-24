"""Synthetic weekly ledgers and archives. No dependencies on a real project."""
import hashlib
import json
from pathlib import Path
import tempfile
import unittest

from shadow_history import load_history


def sha(data):
    return hashlib.sha256(data).hexdigest()


def save(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    raw = value if isinstance(value, bytes) else json.dumps(value).encode()
    path.write_bytes(raw)
    return sha(raw)


class HistoryTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        root = Path(directory.name)
        self.study = root / "Diagnostics/WeeklyCallStudy-20200101"
        self.tasks = root / "tasks"
        self.archive = self.tasks / "abcd-task"
        self.task_path = self.archive / "task.json"
        self.runs, self.events, self.traces, self.commands = [], [], [], []
        self.samples, self.references = {}, {}
        self.task = {
            "id": self.archive.name,
            "knowledgeUsage": {"runs": [{"id": "later-out-of-scope"}]},
            "runtimeObservability": {"history": [
                {"id": "job-1", "runIds": [], "state": "failed"},
            ]},
            "execution": {},
        }
        self.add_call("A", "review", {"verdict": "needs_fix", "can_continue": True,
                                     "findings": [{"z": 1, "a": "私密"}],
                                     "finding_resolutions": [{"text": "private"}]},
                      "needs_fix", code=1)
        self.add_call("B", "blocker-recheck", {"can_continue": True, "verification": [
            {"check_id": "private", "scope": "scope", "status": "failed"}
        ]}, "can_continue", code=0)
        self.add_call("C", "execution", b"", "cancelled", code=None)
        rejected = {"run": {"runId": "A-run"}, "status": "rejected"}
        self.task["execution"] = {
            "recheckDiagnosticsHistory": [rejected],
            "recheckDiagnostics": {"status": "superseded", "run": {"runId": "A-run"}},
            "blockerRecheck": {
                "run": {"runId": "B-run"}, "rejection": rejected,
                "verificationAdoptionDiagnostics": [
                    {"index": 0, "status": "failed", "check_id": "private", "scope": "scope",
                     "code": "current_failure", "disposition": "adopted_failure"},
                ],
            },
            "runCheckpoints": {
                "execution": {"runId": "C-run", "stage": "execution", "status": "cancelled",
                              "commands": [{"eventId": "item_9", "command": "private"}]},
            },
        }
        self.references["B"]["adoption_record"] = True
        self.references["C"].update(detail_preserved=True, cp_count=1)
        self.freeze()

    def add_call(self, call, stage, body, record, code):
        receipt = call + ".json"
        run_id = call + "-run"
        transport = "cli" if call != "B" else "app-server"
        digest = save(self.archive / receipt, body)
        status = "completed" if body else "cancelled"
        failed = int(code != 0)
        fields = {key: len((body or {}).get(key) or [])
                  for key in ("findings", "finding_resolutions", "verification")}
        shared = dict(stage=stage, receipt=receipt, ms=20)
        self.runs.append(dict(shared, id=call, status=status, transport=transport,
                              cmds=1, failed=failed))
        self.events.append(dict(shared, id=call, status=status, task="abcd",
                                decision="not-a-verdict", hash=digest if body else None))
        self.traces.append(dict(shared, run=call, state=status, sha256=digest if body else None))
        self.commands.append(dict(id=call, ord=7, b=100, f=115, exit=code,
                                  status="failed" if failed else "completed"))
        self.samples[call] = dict(run=sha(run_id.encode()), receipt=digest, terminal=status,
                                  applied=bool(body), cmd=1, fail=failed, items=fields)
        self.references[call] = dict(record=record, transport=transport, ms=20, commands=1,
                                     failed=failed, fields=fields, lost_exit=int(code is None),
                                     cp_count=0, detail_preserved=False, adoption_record=False)
        self.task["knowledgeUsage"]["runs"].append(
            dict(id=run_id, transport=transport, stage=stage, status=status, outputApplied=bool(body)))
        self.task["runtimeObservability"]["history"][0]["runIds"].append(run_id)

    def freeze(self):
        save(self.task_path, self.task)
        timeline = {"tasks": {"abcd": {"id": self.archive.name, "runs": self.traces}}}
        sources = {}
        for path, value in [
            (self.study / "runs.json", self.runs),
            (self.study / "commands.json", self.commands),
            (self.study.parent / "WeeklyCounterfactual-20200101/events.json", self.events),
            (self.study.parent / "WeeklyReplay-20200101/timeline.json", timeline),
        ]:
            sources[str(path.relative_to(self.study.parent.parent))] = save(path, value)
        protocol = save(self.study / "event-replay/protocol.json",
                        {"sample": self.samples, "sources": sources})
        controls = save(self.study / "event-replay/controls.json",
                        {"original": {"adopted_failure": 1}, "recompute": {"rejected": 1}})
        comparison = save(self.study / "event-replay/comparison.json",
                          {"runs": self.references, "protocol_sha": protocol,
                           "controls_sha": controls})
        save(self.study / "handoff-replay/protocol.json", {"source": {
            f"Diagnostics/{self.study.name}/event-replay/protocol.json": protocol,
            f"Diagnostics/{self.study.name}/event-replay/comparison.json": comparison,
        }})

    def load(self):
        return load_history(self.study, self.tasks)

    def test_rejection_overrides_report_but_does_not_affect_parent_dispatch(self):
        a, b, c = self.load()
        self.assertFalse(any(x["issues"] for x in (a, b, c)))
        self.assertEqual((a["decision"], a["reported_decision"], a["baseline_decision"]),
                         ("rejected", "needs_fix", "needs_fix"))
        self.assertEqual(a["findings"], [sha('{"a":"私密","z":1}'.encode())])
        self.assertEqual(a["resolutions"], [sha(b'{"text":"private"}')])
        self.assertEqual(b["decision"], "can_continue")
        self.assertEqual(b["transport"], "app-server")
        self.assertFalse(b["rejected"])
        self.assertEqual(b["adoptions"][0]["disposition"], "adopted_failure")
        self.assertEqual(c["decision"], "cancelled")
        self.assertEqual(c["receipt_sha256"], sha(b""))
        self.assertIsNone(c["commands"][0]["exit"])
        self.assertEqual(c["expected_unknown"], 1)
        self.assertEqual(c["checkpoint_count"], 1)
        self.assertEqual(c["job_status"], "failed")
        self.assertTrue(c["checkpoint"])
        self.assertNotIn("before", c["commands"][0])
        self.assertNotIn("private", json.dumps([a, b, c]).replace(str(self.tasks.resolve()), ""))
        self.assertNotIn("私密", json.dumps([a, b, c], ensure_ascii=False))

    def test_missing_receipt_is_not_an_empty_cancellation(self):
        (self.archive / "C.json").unlink()
        c = self.load()[2]
        self.assertIn("missing_or_invalid_receipt", c["issues"])
        self.assertEqual(c["decision"], "unknown")

    def test_changed_or_linked_receipt_is_untrusted(self):
        save(self.archive / "A.json", {"verdict": "pass"})
        path = self.archive / "B.json"
        path.unlink()
        path.symlink_to(self.task_path)
        a, b, _ = self.load()
        self.assertIn("receipt_hash_mismatch", a["issues"])
        self.assertEqual(a["decision"], "unknown")
        self.assertEqual(a["findings"], [])
        self.assertEqual(b["receipt"], "")
        self.assertIn("missing_or_invalid_receipt", b["issues"])

    def test_missing_archive_cannot_use_comparison_as_decision(self):
        self.task_path.unlink()
        for row in self.load():
            self.assertIn("missing_or_invalid_task", row["issues"])
            self.assertEqual(row["decision"], "unknown")
            self.assertEqual(row["run"], "")

    def test_wrong_run_and_adoption_do_not_fall_back_to_order(self):
        self.task["knowledgeUsage"]["runs"][1]["id"] = "A-other"
        self.task["execution"]["blockerRecheck"]["verificationAdoptionDiagnostics"][0]["scope"] = "other"
        save(self.task_path, self.task)
        a, b, _ = self.load()
        self.assertIn("missing_run", a["issues"])
        self.assertIn("adoption_identity_mismatch", b["issues"])

    def test_comparison_value_is_not_used_to_derive_decision(self):
        self.add_call("D", "blocker-recheck", {"can_continue": False, "verification": None},
                      "old-decision", code=0)
        self.freeze()
        d = self.load()[-1]
        self.assertEqual(d["issues"], [])
        self.assertEqual(d["reported_decision"], "hold")
        self.assertEqual(d["decision"], "hold")
        self.assertEqual(d["baseline_decision"], "old-decision")

    def test_detached_comparison_rejected(self):
        save(self.study / "event-replay/comparison.json",
             {"protocol_sha": sha((self.study / "event-replay/protocol.json").read_bytes())})
        with self.assertRaisesRegex(ValueError, "handoff_hash_mismatch"):
            self.load()

    def test_disposition_compared_against_independent_original_counts(self):
        entry = self.task["execution"]["blockerRecheck"]["verificationAdoptionDiagnostics"][0]
        entry["disposition"] = "rejected"
        save(self.task_path, self.task)
        a, b, _ = self.load()
        self.assertEqual(a["decision"], "rejected")
        self.assertIn("adoption_totals_mismatch", b["issues"])
        self.assertEqual(b["decision"], "unknown")
        save(self.study / "event-replay/controls.json", {"original": {"rejected": 1}})
        with self.assertRaisesRegex(ValueError, "controls_hash_mismatch"):
            self.load()

    def test_inconsistent_counts_and_ambiguous_commands(self):
        self.commands.pop()
        save(self.study / "commands.json", self.commands)
        with self.assertRaisesRegex(ValueError, "source_hash_mismatch"):
            self.load()
        self.freeze()
        self.assertIn("command_ledger_mismatch", self.load()[2]["issues"])
        self.commands.append(self.commands[0])
        self.freeze()
        with self.assertRaisesRegex(ValueError, "invalid_command_identity"):
            self.load()
