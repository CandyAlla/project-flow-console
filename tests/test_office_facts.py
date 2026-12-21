"""Meetings consume only project-local snapshots, never live workers or PRD readers."""
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from director_store import DirectorStore
import office_facts
import task_manager
import task_manager_analysis
from test_task_manager import MAPPING, result


class MeetingFactsTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.runtime = Path(temporary.name).resolve()
        self.project = {"id": "one", "name": "One", "repoRoot": ""}
        self.root = task_manager.manager_root(self.runtime)

    def task(self, task_id, **fields):
        file = self.runtime / "one" / "tasks" / task_id / "task.json"
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(json.dumps({"id": task_id, "title": task_id, "version": "1.0", **fields}))
        return file

    def manager(self):
        self.root.mkdir(parents=True)
        (self.root / "settings.json").write_text('{"enabled":true}')
        catalog = task_manager.Manager(self.root)
        state = catalog.connect_source("one", result([
            {"key": "a", "title": "切换车辆", "version": "1.0"},
            {"key": "b", "title": "弹窗", "version": "1.0"},
            {"key": "c", "title": "另一版本", "version": "2.0"},
            {"key": "d", "title": "未分版", "version": ""},
        ]), MAPPING, {})
        catalog.set_version("one", "1.0", "current")
        return catalog, [r["id"] for r in state["requirements"]]

    def snapshot(self, version="1.0"):
        return office_facts.snapshot(self.runtime, self.project, version)

    def test_disabled_manager_independent_tasks_and_active_state_before_historical_review(self):
        self.task("progress", activeJob="execution", execution={"review": {"verdict": "needs_fix"}})
        self.task("queued", jobState="queued")
        self.task("wait", stage="verify")
        self.task("done", stage="knowledge", git={"committed": True}, verification={"approved": True})
        self.task("blocked", stage="execute", execution={"review": {"verdict": "needs_fix",
                  "findings": [{"title": "存档被覆盖", "body": "private-body"}]}, "logs": ["private-log"]})
        self.task("unknown", stage="input")
        self.task("archived", archivedAt="yesterday")
        self.task("missing", version="")
        self.task("other", projectId="two")
        self.task("different", version="2.0")
        with patch("subprocess.Popen", side_effect=AssertionError("unexpected process")):
            data = self.snapshot()
        self.assertFalse(self.root.exists())
        self.assertEqual(data["counts"], {"total": 6, "done": 1, "running": 1, "queued": 1,
                                          "blocked": 1, "waiting": 1, "other": 1})
        self.assertEqual(data["coverage"], {"requirements": 0, "standalone": 6, "unbound": 0,
                                            "unassigned": 1, "unreadable": 1})
        facts = {r["task"]: r for r in data["facts"]}
        self.assertEqual(facts["progress"]["status"], "running")
        self.assertIn("存档被覆盖", facts["blocked"]["detail"])
        self.assertNotIn("private-", json.dumps(data))
        self.assertFalse(any(r["current"] for r in office_facts.versions(self.runtime, self.project)))

    def test_binding_wins_over_base_without_recounting_or_leaking_another_version(self):
        manager, (a, _, c, d) = self.manager()
        for requirement, task in [(a, "bound"), (c, "different"), (d, "unassigned")]:
            self.task(task, worktree={"base": "feature/1.0"}, stage="verify", archivedAt="now" if task == "bound" else "")
            manager.bind(requirement, "one", task)
        self.task("unlinked", version="2.0", worktree={"base": "feature/1.0_ios"})
        self.task("pending", version="1.0")
        manager.set_version("one", "3.0", "planned")
        before = {p: p.read_bytes() for p in self.runtime.rglob("*") if p.is_file()}
        with patch("subprocess.Popen", side_effect=AssertionError("unexpected process")):
            self.assertEqual(office_facts.versions(self.runtime, self.project), [
                {"version": "1.0", "current": True, "total": 4},
                {"version": "3.0", "current": False, "total": 0},
                {"version": "2.0", "current": False, "total": 1}])
            data = self.snapshot()
        self.assertEqual(before, {p: p.read_bytes() for p in self.runtime.rglob("*") if p.is_file()})
        facts = data["facts"]
        self.assertEqual([r["id"] for r in facts], ["F1", "F2", "F3", "F4"])
        self.assertEqual({r["task"] for r in facts}, {"bound", "", "unlinked", "pending"})
        self.assertEqual(facts[0]["status"], "waiting")
        self.assertIn("归档不代表完成", facts[0]["detail"])
        self.assertEqual(data["coverage"]["unassigned"], 1)
        self.assertEqual(data["coverage"]["unbound"], 1)
        for version in ("", "   ", "__unassigned__", "3.0", "4.0", None):
            with self.subTest(version=version), self.assertRaises(ValueError):
                self.snapshot(version)

    def test_director_and_manual_snapshots_cannot_approve_an_unverified_task(self):
        manager, (a, b, _, _) = self.manager()
        manager.bind(a, "one", "gone")
        manager.set_progress(a, "one", "completed", "private-note", "private-evidence", manager.state("one")["revision"])
        store = DirectorStore(self.root)
        store.configure("one", "1.0", enabled=True)
        store.select("one", "1.0", b, True)
        token = store.claim("one", "1.0", b)["token"]
        store.finish("one", "1.0", b, token, "blocked", "等待打包 https://test/private-link")
        data = self.snapshot()
        self.assertEqual(data["counts"]["done"], 0)
        self.assertEqual(data["counts"]["blocked"], 1)
        self.assertIn("缺失或不可读", data["facts"][0]["detail"])
        self.assertIn("等待打包", data["facts"][1]["detail"])
        self.assertNotIn("private-", json.dumps(data))
        self.assertNotIn(token, json.dumps(data))

    def test_rebinding_during_read_is_not_mixed_into_the_previous_version(self):
        manager, (_, _, other, _) = self.manager()
        self.task("will-move")
        original = office_facts.console.summaries

        def move(*args, **kwargs):
            manager.bind(other, "one", "will-move")
            return original(*args, **kwargs)

        with patch.object(office_facts.console, "summaries", side_effect=move):
            with self.assertRaisesRegex(ValueError, "已变化"):
                self.snapshot()
        self.assertEqual(self.snapshot()["counts"]["total"], 2)
        self.assertEqual(self.snapshot("2.0")["facts"][0]["task"], "will-move")

    def test_compatible_analysis_only_and_sensitive_fields_are_never_exported(self):
        manager, (a, b, c, _) = self.manager()
        scope = task_manager_analysis._material(manager.state("one"), "1.0")[1]
        report = {"findings": [
            {"title": "返奖重复", "requirementIds": [a, b], "impact": "离线重试 token=private-token",
             "evidence": [{"quote": "private-quote"}]},
            {"title": "private-other-version", "requirementIds": [a, c]}],
            "dependencies": [{"prerequisiteId": a, "dependentId": b, "reason": "须先决定次数"}],
            "questions": [{"requirementIds": [b], "question": "何时补发？"}]}
        run = {"scope": scope, "report": report, "projectId": "one", "version": "1.0", "status": "partial",
               "coverage": {"totalRequirements": 2, "requirementsWithReadPrd": 1},
               "createdAt": "2026-10-11", "updatedAt": "2026-10-12", "documents": [{"body": "private-body"}]}
        path = self.root / "analysis" / "run.json"
        path.parent.mkdir()
        path.write_text(json.dumps(run))
        for project, version in [("two", "1.0"), ("one", "2.0")]:
            (path.parent / f"{project}.json").write_text(json.dumps({
                **run, "createdAt": "2026-10-14", "projectId": project, "version": version, "report": {}}))
        data = self.snapshot()
        second = data["facts"][1]["detail"]
        for term in ("F1", "返奖重复", "须先决定次数", "何时补发"):
            self.assertIn(term, second)
        self.assertNotIn("private-", json.dumps(data, ensure_ascii=False))
        self.assertIn("1/2 项有已读 PRD", "".join(data["warnings"]))
        for change in [{"stale": True}, {"scope": {"inputDigest": "different"}},
                       {"codeContext": {"changedDuringAnalysis": True}}]:
            path.write_text(json.dumps({**run, **change}))
            data = self.snapshot()
            self.assertNotIn("返奖重复", data["facts"][1]["detail"])
            self.assertIn("未引用", "".join(data["warnings"]))

    def test_title_and_details_are_bounded_and_redacted(self):
        self.task("secret", title="api_key=private-key /Users/foo/private-path abc@private-email.net " + "多" * 5000,
                  sourceText="private-text", discussion={"messages": [{"text": "private-message"}]},
                  execution={"status": "blocked", "blockers": ["Bearer private-value " + "多" * 3000]}, stage="execute")
        fact, = self.snapshot()["facts"]
        self.assertNotIn("private-", json.dumps(fact))
        self.assertLessEqual(len(fact["title"]), 120)
        self.assertLessEqual(len(fact["detail"]), 620)


if __name__ == "__main__":
    unittest.main()
