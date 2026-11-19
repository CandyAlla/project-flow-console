"""Writer evidence controls staging attribution; a concurrent diff does not."""
import copy
import json
from pathlib import Path
import tempfile
import unittest

import codex_output
import write_ownership as ownership


class WriteOwnershipTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        self.task = {"worktree": {"path": str(self.root)}, "execution": {
            "result": {"changed_files": [], "verification": [{"status": "failed"}]},
            "taskChangedFiles": [], "taskChangedFileFingerprints": {}},
            "verification": {"approved": False, "checks": [{"passed": False}]},
            "git": {"committed": False}}
        ownership.begin(self.task["execution"], "attempt", self.root, "now")
        ownership.start(self.task["execution"], "run", self.root, "now")

    def event(self, *paths, app=False):
        item = {"id": "write", "type": "fileChange" if app else "file_change",
                "status": "completed", "changes": [{"path": p} for p in paths]}
        return {"method": "item/completed", "params": {"item": item}} if app else {"type": "item.completed", "item": item}

    def test_completed_report_owns_only_declared_shell_paths(self):
        report = {"changed_files": ["code.py"]}
        observation = ownership.reconcile(self.task, {}, {"code.py": "code", "font.asset": "font"},
                                           reported_files=report["changed_files"], attempt_id="attempt")
        self.assertEqual(self.task["execution"]["taskChangedFiles"], ["code.py"])
        self.assertEqual(self.task["execution"]["taskMixedChangedFiles"], ["font.asset"])
        self.assertEqual(observation["unattributedChangedFiles"], ["font.asset"])
        self.assertEqual(report["changed_files"], ["code.py"])
        self.assertEqual(self.task["execution"]["result"]["changed_files"], [])

    def test_empty_report_never_claims_concurrent_font_delta(self):
        ownership.reconcile(self.task, {}, {"font.asset": "font"}, reported_files=[])
        self.assertEqual(self.task["execution"]["taskChangedFiles"], [])
        self.assertEqual(self.task["execution"]["taskUnattributedChangedFiles"], ["font.asset"])

    def test_interrupted_explicit_receipt_is_independent_of_knowledge_usage(self):
        for app in (False, True):
            with self.subTest(app=app):
                task = copy.deepcopy(self.task)
                ownership.record(task["execution"], "run", self.event("code.py", app=app), {"code.py": "code"}, "now")
                ownership.reconcile(task, {}, {"code.py": "code", "foreign.py": "other"}, attempt_id="attempt")
                self.assertEqual(task["execution"]["taskChangedFiles"], ["code.py"])
                self.assertEqual(task["execution"]["taskMixedChangedFiles"], ["foreign.py"])
                self.assertNotIn("knowledgeUsage", task)

    def test_interrupted_shell_text_is_not_a_write_receipt(self):
        event = {"type": "item.completed", "item": {"type": "command_execution", "id": "shell",
                 "command": "python -c 'write code.py'", "exit_code": 0}}
        ownership.record(self.task["execution"], "run", event, {"code.py": "code"}, "now")
        ownership.reconcile(self.task, {}, {"code.py": "code"})
        self.assertEqual(self.task["execution"]["taskChangedFiles"], [])
        self.assertEqual(self.task["execution"]["writeOwnership"]["events"][0]["paths"], [])

    def test_foreign_dirty_path_remains_mixed_even_when_report_and_tool_claim_it(self):
        ownership.record(self.task["execution"], "run", self.event("foreign.py"), {"foreign.py": "after"}, "now")
        ownership.reconcile(self.task, {"foreign.py": "before"}, {"foreign.py": "after"}, reported_files=["foreign.py"])
        self.assertEqual(self.task["execution"]["taskChangedFiles"], [])
        self.assertEqual(self.task["execution"]["taskMixedChangedFiles"], ["foreign.py"])

    def test_stale_fingerprint_or_attempt_cannot_claim_changed_file(self):
        ownership.record(self.task["execution"], "run", self.event("code.py"), {"code.py": "first"}, "now")
        for after, attempt in (("later", "attempt"), ("first", "other-attempt")):
            task = copy.deepcopy(self.task)
            ownership.reconcile(task, {}, {"code.py": after}, attempt_id=attempt)
            self.assertEqual(task["execution"]["taskChangedFiles"], [])

    def test_paths_reject_traversal_and_symlinks(self):
        (self.root / "linked").symlink_to(self.root.parent, target_is_directory=True)
        for value in ("../code.py", str(self.root.parent / "code.py"), "linked/code.py", "", None):
            self.assertIsNone(ownership.relative_path(value, self.root))
        self.assertEqual(ownership.relative_path(str(self.root / "code.py"), self.root), "code.py")
        self.assertEqual(ownership.write_paths({"method": "item/completed", "params": []}, self.root), [])

    def test_clean_restoration_does_not_create_stageable_deletion(self):
        execution = self.task["execution"]
        execution.update(taskChangedFiles=["code.py"], taskChangedFileFingerprints={"code.py": "old"})
        ownership.reconcile(self.task, {"code.py": "old"}, {}, reported_files=["code.py"])
        self.assertEqual(execution["taskChangedFiles"], [])

    def legacy_task(self):
        task = copy.deepcopy(self.task)
        execution = task["execution"]
        execution.pop("writeOwnership")
        source = self.root / "execution-123.json"
        source.write_text(json.dumps({"changed_files": []}))
        source.with_suffix(".schema.json").write_text(json.dumps({"type": "object", "required": ["changed_files"],
            "properties": {"changed_files": {"type": "array", "items": {"type": "string"}}}, "additionalProperties": False}))
        stamp = "2026-11-06T08:00:00+00:00"
        execution.update(implementationAttempt={"id": "old-attempt", "status": "completed", "worktree": str(self.root),
            "startedAt": stamp, "finishedAt": stamp, "beforeSnapshot": {}, "afterSnapshot": {"font.asset": "a" * 64},
            "changedFiles": ["font.asset"]}, lastCodexRun={"sessionSlot": "execution", "runId": "old-run",
            "outputPath": str(source), "finishedAt": stamp}, taskChangedFiles=["font.asset"],
            taskChangedFileFingerprints={"font.asset": "a" * 64})
        execution["result"]["changed_files"] = ["font.asset"]
        task["knowledgeUsage"] = {"runs": [{"id": "old-run", "stage": "execution", "status": "completed", "createdAt": stamp}]}
        return task, source

    def repair(self, task, current=None):
        return ownership.legacy_empty_report_repair(task, self.root, current or {"font.asset": "a" * 64},
                                                   codex_output.parse_structured_output, at="now")

    def test_legacy_repair_is_audited_downgrade_and_does_not_touch_source_or_gates(self):
        task, source = self.legacy_task()
        original = source.read_bytes()
        gates = copy.deepcopy((task["verification"], task["git"], task["execution"]["result"]["verification"]))
        (self.root / "font.asset").write_text("Preserve all file contents")
        self.assertEqual(self.repair(task), ["font.asset"])
        self.assertEqual(task["execution"]["taskChangedFiles"], [])
        self.assertEqual(task["execution"]["taskMixedChangedFiles"], ["font.asset"])
        self.assertEqual(task["execution"]["result"]["changed_files"], [])
        self.assertEqual(task["execution"]["writeOwnershipRepairs"][0]["previousReportedFiles"], ["font.asset"])
        self.assertEqual(gates, (task["verification"], task["git"], task["execution"]["result"]["verification"]))
        self.assertEqual(source.read_bytes(), original)
        self.assertEqual((self.root / "font.asset").read_text(), "Preserve all file contents")
        self.assertEqual(self.repair(task), [])

    def test_legacy_repair_rejects_missing_or_changed_evidence(self):
        for mutation in ("active", "approved", "committed", "fingerprint", "raw", "run", "receipt", "snapshot"):
            with self.subTest(mutation=mutation):
                task, source = self.legacy_task()
                if mutation == "active": task["activeJob"] = "execution"
                elif mutation == "approved": task["verification"]["approved"] = True
                elif mutation == "committed": task["git"]["committed"] = True
                elif mutation == "fingerprint": task["execution"]["taskChangedFileFingerprints"]["font.asset"] = "b" * 64
                elif mutation == "raw": source.write_text('{"changed_files":["font.asset"]}')
                elif mutation == "run": task["execution"]["lastCodexRun"]["runId"] = "new-run"
                elif mutation == "receipt": task["execution"]["writeOwnership"] = {"runId": "old-run"}
                before = copy.deepcopy(task)
                current = {"font.asset": "b" * 64} if mutation == "snapshot" else None
                self.assertEqual(self.repair(task, current), [])
                self.assertEqual(task, before)


if __name__ == "__main__":
    unittest.main()
