"""Read saved tasks and real isolated Git history. Never install a worker."""
from __future__ import annotations

import json
import sqlite3
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import delivery_console as console
import delivery_http
import delivery_intake
import hub
import task_manager
from test_task_manager import MAPPING, result
from test_task_manager_routes import FakeHandler


class InboxTests(unittest.TestCase):
    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.root = Path(d.name).resolve()
        self.projects = [dict(id=k, name=k, repoRoot="") for k in ("one", "two")]

    def save(self, key, project="one", **extra):
        path = self.root / project / "tasks" / key / "task.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"id": key, "title": "相同名称", **extra}))
        return path

    def test_home_does_not_start_workers_or_read_personal_lists_or_rewrite_snapshots(self):
        path = self.save("a", stage="plan", plan={"status": "ready"})
        self.save("b", stage="verify", git={"committed": True}, acceptanceMode="device_after_commit")
        self.save("c", stage="input")
        self.save("d", stage="plan", archivedAt="now", plan={"status": "ready"})
        self.save("a", "two", stage="execute", execution={"status": "error"})
        self.save("e", "two", activeJob="execution", jobState="running")
        before = {p: p.read_bytes() for p in self.root.rglob("*.json")}
        with patch.object(hub.REGISTRY, "discover", return_value=(self.projects, [])), \
                patch.object(hub.REGISTRY, "runtime_base", self.root), \
                patch.object(hub.WORKERS, "ensure", side_effect=AssertionError), \
                patch.object(console, "get_catalog", side_effect=AssertionError):
            handler = FakeHandler("/api/hub/inbox")
            handler.host_allowed = lambda: True
            hub.HubHandler.do_GET(handler)
            self.assertEqual(handler.status, 200)
            data = handler.result
        self.assertEqual(set(g["category"] for g in data["groups"]), {"mine","automatic","external","exception"})
        self.assertEqual(len(data["groups"]), 4)
        self.assertEqual(len(data["tasks"]), 6)
        self.assertEqual(before, {p: p.read_bytes() for p in self.root.rglob("*.json")})
        with patch.object(console, "read_task", side_effect=AssertionError):
            self.assertEqual(console.inbox(self.root, self.projects)["tasks"], data["tasks"])
        path.write_text("{broken")
        stale = console.inbox(self.root, self.projects)
        self.assertEqual(len(stale["errors"]), 1)
        self.assertFalse(any(x["category"] == "mine" for x in stale["groups"]))

    def test_group_by_project_and_exact_scheduled_build_scope(self):
        for project in ("one", "two"):
            for key in ("a", "b", "c"):
                self.save(key,project,stage="verify",git={"committed":True},acceptanceMode="device_after_commit",
                          acceptancePlatforms=["ios"] if key == "c" else ["android"],
                          handoffSchedule={"buildBranch":"release/1.2"})
        data = console.inbox(self.root, self.projects)
        self.assertEqual([len(row["members"]) for row in data["groups"]], [2,2,1,1])

    def test_cross_project_mismatch_path_traversal_symlink_and_missing_token(self):
        target = self.save("wrong", projectId="two")
        symlink = target.parent.parent/"other"
        symlink.symlink_to(target.parent, target_is_directory=True)
        result = console.inbox(self.root, self.projects)
        self.assertEqual(len(result["errors"]), 2)
        self.assertFalse(result["tasks"])
        for key in ("../one", "wrong", "other"):
            with self.assertRaises(ValueError):
                console.detail(self.root, "one", "", key)
        for method in ("GET", "POST"):
            handler = FakeHandler("/api/delivery/detail", authorized=False)
            delivery_http.handle(handler, method, self.root, lambda: self.fail("unauthorized read"), "token")
            self.assertEqual((handler.status,handler.reads), (403,0))


class DeliveryTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.base = Path(directory.name).resolve()
        self.repo = self.base / "example"
        self.repo.mkdir()
        self.git("init","-q","-b","release/1.0")
        self.start = self.add("note","start")
        self.head = self.add("feature","implemented")
        self.git("branch","my-task")
        self.path = self.base / "one/tasks/job/task.json"
        self.path.parent.mkdir(parents=True)
        self.task = {"id":"job", "title":"首插豁免", "stage":"execute",
                     "worktree":{"base":"release/1.0","preparedCommit":self.start, "branch":"my-task"},
                     "execution":{"review":{"verdict":"skipped"},"taskChangedFiles":["feature"]}}
        self.save()
        self.form = dict(task="job",branch="release/1.0",base=self.start,commit=self.head,
                         actor="核对人",note="目标与原需求一致，待审查")

    def git(self,*args):
        return subprocess.check_output(["git","-c","user.name=Delivery Test","-c",
            "user.email=delivery@example.invalid",*args],cwd=self.repo,text=True).strip()

    def save(self):
        self.path.write_text(json.dumps(self.task))

    def add(self,name,value):
        (self.repo / name).write_text(value)
        self.git("add",name)
        self.git("commit","-q","-m","change")
        return self.git("rev-parse","HEAD")

    def preview(self,**changes):
        return delivery_intake.preview(self.base,"one",self.repo,{**self.form,**changes})

    def post(self,**changes):
        return delivery_intake.record(self.base,"one",self.repo,{**self.form,**changes})

    def manager(self):
        root = task_manager.manager_root(self.base)
        root.mkdir(parents=True)
        (root/"settings.json").write_text('{"enabled":true}')
        m = task_manager.Manager(root)
        state = m.connect_source("one", result([{"key":"x","title":"private","version":"1.0"}]),MAPPING,{})
        return m, state["requirements"][0]["id"]

    def send(self, route, payload=None, project="one"):
        handler = FakeHandler("/api/delivery/" + route, payload)
        projects = lambda: ([{"id":project,"repoRoot":str(self.repo),"name":"Demo"}],[])
        delivery_http.handle(handler,"POST" if payload else "GET",self.base,projects,"secret")
        return handler

    def test_ancestry_does_not_establish_final_behavior_or_approval(self):
        self.git("revert","--no-edit",self.head)
        before = self.path.read_bytes()
        board = console.board(self.base,"one",self.repo,"1.0")
        self.assertFalse(board["enabled"])
        t, = board["tasks"]
        self.assertTrue(t["candidate"]["included"])
        self.assertFalse(t["candidate"]["registered"])
        self.assertEqual(t["candidate"]["overlap"],["feature"])
        self.assertEqual(t["candidate"]["returnedToBase"],["feature"])
        self.assertEqual(t["candidate"]["review"],"skipped")
        self.assertFalse(t["approved"])
        self.assertEqual(self.path.read_bytes(),before)
        self.assertFalse((self.base/"_personal").exists())
        self.assertFalse(list(self.base.rglob("*.sqlite3")))
        self.assertFalse(console.board(self.base,"one",self.repo,"2.0")["tasks"])

    def test_read_only_preview_and_stale_record_never_authorize_a_write(self):
        before = self.path.read_bytes()
        result = self.preview()
        self.assertEqual(result["blocked"],[])
        self.assertEqual(result["paths"],["feature"])
        self.assertFalse(list(self.base.rglob("*.sqlite3")))
        self.add("feature","late change")
        with self.assertRaises(ValueError):
            self.post(basis=result["basis"])
        row = self.post(basis=self.preview()["basis"])
        with self.assertRaises(ValueError):
            self.post(basis=row["basis"])
        self.assertEqual(self.path.read_bytes(),before)
        self.assertEqual(self.git("status","--porcelain"),"")
        self.post(revoke=row["id"],basis=row["basis"])
        self.assertFalse(console.board(self.base,"one",self.repo)["intakes"])
        self.assertEqual(self.path.read_bytes(),before)

    def test_wrong_baseline_hidden_midchain_changes_and_complete_revert(self):
        other = self.add("unrelated","mixed")
        self.git("revert","--no-edit",other)
        newbase = self.git("rev-parse","HEAD")
        tip = self.add("feature","latest")
        self.git("branch","-f","my-task",tip)
        r = self.preview(commit=tip)
        self.assertEqual(r["unattributed"],["unrelated"])
        self.assertTrue(r["blocked"])
        self.assertTrue(self.preview(base=newbase,commit=tip)["blocked"])
        self.assertTrue(self.preview(task="",goal="目标",expected="继续",base=self.head,commit=newbase)["blocked"])
        with self.assertRaises(ValueError):
            self.preview(branch="HEAD~1")

    def test_free_draft_preserves_goal_and_expires_when_branch_moves(self):
        self.path.unlink()
        args = dict(task="",goal="核对已有功能",expected="仅核对功能",version="1.0")
        r = self.preview(**args)
        row = self.post(**args,basis=r["basis"])
        route = "draft?project=one&id=" + row["id"]
        before = self.send(route)
        self.assertEqual(before.status,200,before.result)
        self.assertEqual(before.result["draft"]["expected"], args["expected"])
        self.assertFalse(self.path.exists())
        self.add("note","next")
        self.assertEqual(self.send(route).status,400)
        self.assertFalse(self.path.exists())

    def test_disabled_manager_hides_referrals_and_never_recreates_a_database(self):
        manager, req = self.manager()
        self.path.unlink()
        args = dict(task="",requirement=req)
        saved = self.post(**args,basis=self.preview(**args)["basis"])
        (manager.root / "settings.json").write_text('{"enabled":false}')
        before = manager.database.read_bytes()
        data = console.board(self.base,"one",self.repo)
        self.assertFalse(data["requirements"])
        self.assertFalse(data["intakes"])
        self.assertEqual(self.send("draft?project=one&id=" + saved["id"]).status,400)
        self.assertEqual(manager.database.read_bytes(),before)

    def test_dirty_worktree_and_old_analysis_never_accepted(self):
        (self.repo/"note").write_text("local")
        r = self.preview(sourceBranch="release/1.0")
        self.assertIn("note",r["dirty"])
        self.assertTrue(r["blocked"])
        self.task["intake"] = {"workflowMode":"analysis"}
        self.save()
        self.assertTrue(self.preview()["blocked"])
        self.assertEqual(self.send("evidence",{"project":"one","task":"job"}).status,400)
        self.assertFalse(list(self.base.rglob("*.sqlite3")))

    def test_branch_without_checkout_revalidated_and_rejected_if_head_moves(self):
        self.assertIn({"branch": "my-task", "path": ""}, self.send("worktrees?project=one").result["worktrees"])
        preview = self.preview(sourceBranch="my-task")
        self.assertEqual(preview["commit"], self.head)
        self.assertEqual(preview["blocked"], [])
        self.git("branch", "-f", "my-task", self.start)
        with self.assertRaises(ValueError):
            self.post(sourceBranch="my-task", basis=preview["basis"])

    def test_same_commit_alias_cannot_hide_original_uncommitted_changes(self):
        tree = self.base / "checkout"
        self.git("worktree", "add", "-q", str(tree), "my-task")
        self.git("branch", "alias")
        self.task["worktree"]["path"] = str(tree)
        self.save()
        (tree / "feature").write_text("uncommitted")
        r = self.preview(sourceBranch="alias")
        self.assertIn("feature", r["dirty"])
        self.assertTrue(r["blocked"])
        with self.assertRaises(ValueError):
            self.post(sourceBranch="alias", basis=r["basis"])

    def test_overview_defers_archived_bindings_until_version_or_history_selected(self):
        self.task["archivedAt"] = "yesterday"
        self.save()
        catalog = {"enabled": True, "requirements": [{"id": "r", "version": "1.0", "taskId": "job"}]}
        with patch.object(console, "get_catalog", return_value=catalog), \
                patch.object(console, "detail", side_effect=ValueError("probe")) as load:
            board = console.board(self.base, "one", self.repo)
            self.assertEqual(board["tasks"], [])
            self.assertEqual(board["versions"], ["1.0"])
            load.assert_not_called()
            console.board(self.base, "one", self.repo, "1.0")
            self.assertEqual(load.call_count, 1)
            console.board(self.base, "one", self.repo, show_archived=True)
            self.assertEqual(load.call_count, 2)

    def test_evidence_corrects_without_mutating_task_and_cannot_cross_projects(self):
        self.task.update(git={"committed":True,"commitId":self.head},stage="verify")
        self.save()
        before = self.path.read_bytes()
        url = "detail?project=one&task=job"
        initial = self.send(url).result["item"]["release"]
        payload = dict(basis=initial["basis"],platform="android",kind="applicability",
                       data=dict(area="backend",reason="未新增事件",source="PRD-1"))
        body = dict(task="job",project="one",payload=payload)
        self.assertEqual(self.send("evidence",body,project="two").status,400)
        saved = self.send("evidence",body)
        self.assertEqual(saved.status,200,saved.result)
        self.assertEqual(len(self.send(url).result["item"]["release"]["history"]),1)
        self.assertEqual(len(self.send("evidence",body).result["release"]["history"]),1)
        self.task["plan"] = {"result":{"scope":["changed"]}}
        self.save()
        self.assertEqual(self.send("evidence",body).status,400)
        changed = self.send(url).result["item"]["release"]
        self.assertFalse(changed["platforms"][0]["active"])
        self.assertEqual(len(changed["history"]),1)
        self.assertEqual(json.loads(before)["git"],json.loads(self.path.read_bytes())["git"])

    def test_opt_out_filters_personal_history_on_read_and_write_without_erasing_it(self):
        import release_evidence
        self.task.update(git={"committed":True,"commitId":self.head},stage="verify")
        self.save()
        scope = console.candidate(self.repo, self.task)
        scope["requirementId"] = "private-requirement"
        private = release_evidence.view(self.base, "one", self.task, scope)
        payload = dict(basis=private["basis"], platform="android", kind="applicability",
                       data=dict(area="backend", reason="private-reason", source="private-material"))
        release_evidence.record(self.base, "one", self.task, scope, payload)
        detail = self.send("detail?project=one&task=job").result["item"]["release"]
        self.assertEqual(detail["history"], [])
        payload.update(basis=detail["basis"], data=dict(area="release",reason="无渠道要求",source="sample"))
        response = self.send("evidence", dict(project="one",task="job",payload=payload))
        self.assertEqual(response.status, 200, response.result)
        self.assertNotIn("private-", json.dumps([detail, response.result]))
        self.assertEqual(len(release_evidence.view(self.base, "one", self.task, scope)["history"]), 2)

    def test_unbound_referral_fences_new_dispatch_and_revocation_releases_it(self):
        m, req = self.manager()
        self.path.unlink()
        revision = m.state("one")["revision"]
        args = dict(task="",requirement=req)
        r = self.preview(**args)
        self.assertFalse(r["blocked"])
        saved = self.post(**args,basis=r["basis"])
        self.assertTrue(delivery_intake.pending(self.base,"one",req))
        self.assertEqual(m.state("one")["revision"],revision + 1)
        self.assertFalse(delivery_intake.pending(self.base,"two",req))
        self.assertNotIn("private",json.dumps(console.inbox(self.base,[dict(id="one",name="one")])))
        self.post(revoke=saved["id"],basis=saved["basis"])
        self.assertFalse(delivery_intake.pending(self.base,"one",req))
        self.assertEqual(m.state("one")["revision"],revision + 2)

    def test_stale_requirement_does_not_reuse_receipt(self):
        m, req = self.manager()
        m.bind(req,"one","job")
        initial = console.detail(self.base,"one",self.repo,"job")[1]["release"]["basis"]
        with sqlite3.connect(m.database) as db:
            db.execute("UPDATE requirements SET source_state='changed' WHERE id=?",(req,))
        self.assertNotEqual(initial,console.detail(self.base,"one",self.repo,"job")[1]["release"]["basis"])

    def test_changed_material_expires_draft_even_when_title_and_git_are_unchanged(self):
        m, req = self.manager()
        self.path.unlink()
        args = dict(task="", requirement=req)
        saved = self.post(**args, basis=self.preview(**args)["basis"])
        route = "draft?project=one&id=" + saved["id"]
        self.assertEqual(self.send(route).status, 200)
        with sqlite3.connect(m.database) as db:
            row = json.loads(db.execute("SELECT data FROM requirements WHERE id=?", (req,)).fetchone()[0])
            row["description"] = "适用范围新增老用户"
            db.execute("UPDATE requirements SET data=? WHERE id=?", (json.dumps(row), req))
        self.assertEqual(self.send(route).status, 400)
        self.assertTrue(delivery_intake.pending(self.base, "one", req))


if __name__ == "__main__":
    unittest.main()
