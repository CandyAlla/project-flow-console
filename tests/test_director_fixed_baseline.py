"""Verify the release snapshot at the boundary between the scheduler and the analysis service."""
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
from threading import Event
from unittest import TestCase

from director_scheduler import _planning, dispatch_baseline
from task_manager import ManagerError
from task_manager_analysis import AnalysisService
from test_task_manager_analysis import FIRST, SECOND, material, report


class FixedReleaseDispatchTests(TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name)
        self.repo = self.base / "release repo"
        subprocess.run(["git", "init", "-q", "-b", "feature/2.0", str(self.repo)], check=True)
        self.code = self.repo / "code.py"
        self.code.write_text("VALUE = 1\n")
        self.git("add", "code.py")
        self.git("commit", "-qm", "baseline")
        self.pin = self.git("rev-parse", "HEAD")
        self.profile = {"id": "sample", "repoRoot": str(self.repo), "defaultBaseBranch": "main"}
        self.catalog = {"projectId": "sample", "requirements": [
            {"id": key, "version": "2.0", "title": title, "description": title + " requirement"}
            for key, title in ((FIRST, "First"), (SECOND, "Second"))]}

    def git(self, *args):
        return subprocess.check_output(["git", "-C", str(self.repo), "-c", "user.name=Test", "-c",
                                        "user.email=test@example.invalid", "-c", "core.hooksPath=/dev/null", *args],
                                       text=True).strip()

    def test_release_is_resolved_even_when_only_another_branch_has_a_checkout(self):
        self.git("switch", "-qc", "other")
        self.code.write_text("OTHER = 1\n")
        self.git("commit", "-qam", "only on other")
        profile, pin = dispatch_baseline(self.profile, "2.0")
        self.assertEqual((profile["dispatchBranch"], pin), ("feature/2.0", self.pin))
        self.assertNotEqual(pin, self.git("rev-parse", "HEAD"))
        self.git("branch", "release/2.0")
        with self.assertRaisesRegex(ManagerError, "唯一确定"):
            dispatch_baseline(self.profile, "2.0")

    def test_model_validation_and_dispatch_use_the_same_commit_while_release_moves(self):
        self.code.write_text("VALUE = 2\n")
        entered, release = Event(), Event()
        observed = []

        def model(requirements, documents, code, context):
            checkout = Path(code["repoRoot"])
            entered.set()
            if not release.wait(10):
                raise RuntimeError("test did not release the model")
            observed.append((checkout.resolve() != self.repo.resolve(), (checkout / "code.py").read_text()))
            return report(requirements, documents, code, context)

        runtime = self.base / "runtime"
        service = AnalysisService(runtime / "manager", runtime, reader=material, model=model)
        self.addCleanup(service.shutdown)
        self.addCleanup(release.set)

        def planning():
            return _planning(service, self.profile, self.catalog, "2.0", lambda: True)

        _, wait, first_id = planning()
        self.assertTrue(wait)
        self.assertTrue(entered.wait(10))
        self.git("commit", "-qam", "parallel release change")
        self.code.write_text("VALUE = 3\n")
        self.assertEqual(planning()[2], first_id)
        with service.lock:
            worker = service.contexts[first_id].thread
        release.set()
        worker.join(10)
        self.assertFalse(worker.is_alive())
        self.assertEqual(observed, [(True, "VALUE = 1\n")])
        self.assertTrue(service.runs[first_id]["report"], service.runs[first_id].get("error"))
        accepted, reason, _ = planning()
        self.assertEqual(reason, "")
        self.assertEqual(accepted["_dispatchCommit"], self.pin)
        self.assertEqual(len(service.runs), 1)
        self.assertNotEqual(self.git("rev-parse", "HEAD"), self.pin)
        self.assertEqual(self.git("status", "--short"), "M code.py")
        self.assertEqual(self.git("worktree", "list", "--porcelain").count("worktree "), 1)

        self.catalog["requirements"][0]["description"] = "A new product decision"
        _, wait, second_id = planning()
        self.assertTrue(wait)
        self.assertNotEqual(first_id, second_id)
        self.assertEqual(service.runs[second_id]["codeContext"]["dispatchCommit"], self.git("rev-parse", "HEAD"))
