"""Isolated manager, local Git and scheduler, with no network or model calls."""
from __future__ import annotations

import json
import subprocess
import tempfile
import unittest
from pathlib import Path
from threading import Event, RLock
from types import SimpleNamespace
from unittest.mock import Mock, patch
import uuid

import delivery_console
import director_scheduler
from director_store import DirectorStore
import manager_delivery
from task_manager import Manager, ManagerError, manager_root
import task_manager_http
import task_rules
from test_task_manager import MAPPING, result
from test_task_manager_routes import FakeHandler
from verification_results import manual_cases_digest


class SharedVersionTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.base = Path(directory.name).resolve()
        self.repo = self.base / "repo"
        self.repo.mkdir()
        self.git("init", "-q", "-b", "feature/2.0")
        self.git("commit", "-q", "--allow-empty", "-m", "base")
        start = self.git("rev-parse", "HEAD")
        (self.repo / "feature").write_text("implemented")
        self.git("add", "feature")
        self.git("commit", "-q", "-m", "feature")
        self.head = self.git("rev-parse", "HEAD")
        self.root = manager_root(self.base)
        self.root.mkdir(parents=True)
        (self.root / "settings.json").write_text('{"enabled":true}')
        self.manager = Manager(self.root)
        self.rows = [{"key": "a", "title": "回流", "version": "2.0"},
                     {"key": "b", "title": "活跃下降", "version": "2.0"},
                     {"key": "c", "title": "同名不同版本", "version": "1.0"}]
        state = self.manager.connect_source("one", result(self.rows), MAPPING, {})
        self.first, self.second, self.other = [r["id"] for r in state["requirements"]]
        self.key = str(uuid.uuid4())
        self.manager.bind(self.first, "one", self.key)
        self.path = self.base / "one" / "tasks" / self.key / "task.json"
        self.path.parent.mkdir(parents=True)
        self.task = {"id": self.key, "title": "共同功能", "projectId": "one", "stage": "commit",
                     "git": {"committed": True, "commitId": self.head},
                     "worktree": {"base": "feature/2.0", "preparedCommit": start}}
        proposal = {"rules": [{"id": "R1", "statement": "资格只消费一次", "applies_to": ["回流", "下降"],
                                "expected_behavior": "只消费一次", "source": "需求", "excludes": [], "supersedes": []}],
                    "checks": [{"check_id": "check.one", "rule_ids": ["R1"], "scope": "首插",
                                "phase": "acceptance", "required": True, "pass_criteria": "同时命中一次"}]}
        task_rules.update_from_discussion(self.task, {"rule_contract": proposal}, "now")
        rule = task_rules.plan_binding(self.task)
        self.task["plan"] = {"ruleContractDigest": rule, "approved": True}
        task_rules.confirm(self.task, "now")
        cases = [{"title": "同时命中", "rule_ids": ["R1"], "case_id": "both"}]
        self.task["execution"] = {"status": "complete", "review": {"verdict": "pass", "rule_contract_digest": rule},
                                  "result": {"manual_cases": cases}}
        self.task["verification"] = {"approved": True, "approvedAt": "now", "checks": [True],
                                     "ruleContractDigest": rule, "case_digest": manual_cases_digest(cases, rule)}
        self.write_task()
        self.profile = {"id": "one", "repoRoot": str(self.repo)}
        self.store = DirectorStore(self.root)

    def git(self, *args):
        return subprocess.check_output(["git", "-C", str(self.repo), "-c", "user.name=Local Test", "-c",
                                        "user.email=local@example.org", "-c", "commit.gpgsign=false", *args], text=True).strip()

    def write_task(self):
        self.path.write_text(json.dumps(self.task))

    def request(self, data=None, authorized=True):
        path = "/api/task-manager/shared-delivery"
        if data is None:
            path += f"?projectId=one&requirementId={self.second}&taskId={self.key}"
        handler = FakeHandler(path, data, authorized)
        task_manager_http.handle(handler, runtime_base=self.base, method="POST" if data is not None else "GET",
                                 mode="hub", token="test", projects=lambda: [self.profile], task_lookup=Mock())
        return handler

    def payload(self, action="confirmed", **extra):
        preview = self.request()
        self.assertEqual(preview.status, 200, preview.result)
        return {"projectId": "one", "revision": preview.result["revision"], "requirementId": self.second,
                "taskId": self.key, "basis": preview.result["basis"], "actor": "owner", "scope": "两类触发仅一次",
                "evidence": "本地对照两份材料", "action": action, "ruleIds": ["R1"], "cases": [0],
                "platforms": ["manual"], **extra}

    def save(self, action="confirmed", **extra):
        response = self.request(self.payload(action, **extra))
        self.assertEqual(response.status, 200, response.result)

    def relation(self):
        state = manager_delivery.catalog(self.base, "one", "2.0", repo_root=self.repo)
        self.assertEqual(len(state["requirements"]), 2)
        return state["requirements"][1]["sharedDelivery"]

    def test_independent_acceptance_revoke_and_no_change_to_direct_binding(self):
        original = self.path.read_bytes()
        self.assertEqual(self.request(authorized=False).status, 403)
        data = self.payload()
        self.assertEqual(self.request(data).status, 200)
        self.assertEqual(self.request(data).status, 409)
        self.assertFalse(self.relation()["accepted"])
        board = delivery_console.board(self.base, "one", self.repo, "2.0")
        self.assertEqual(len(board["requirements"]), 2)
        self.assertEqual(board["requirements"][0]["taskId"], self.key)
        self.assertFalse(board["requirements"][1]["taskId"])
        self.assertEqual(board["requirements"][1]["sharedDelivery"]["status"], "confirmed")
        self.save("accept")
        self.assertTrue(self.relation()["accepted"])
        self.task["verification"]["checks"] = [False]
        self.write_task()
        self.assertFalse(self.relation()["accepted"])
        self.assertEqual(self.request(self.payload("accept")).status, 409)
        self.path.write_bytes(original)
        self.save("revoked")
        self.assertFalse(self.relation()["accepted"])
        self.assertEqual(self.relation()["status"], "revoked")
        self.assertEqual([r["action"] for r in self.request().result["history"]], ["revoked", "accept", "confirmed"])
        self.assertEqual(self.path.read_bytes(), original)
        self.assertIsNone(self.manager.state("one")["requirements"][1]["binding"])

    def test_registration_cannot_cross_projects_versions_or_unseen_inputs(self):
        data = self.payload()
        for values in ({"requirementId": self.other}, {"requirementId": self.first}, {"projectId": "two"},
                       {"basis": "old"}, {"cases": [True]}, {"cases": []}, {"ruleIds": ["missing"]},
                       {"platforms": ["android"]}, {"action": "partial", "dispatchGaps": True}):
            with self.subTest(values=values):
                self.assertGreaterEqual(self.request({**data, **values}).status, 400)
        self.task["git"]["committed"] = False
        self.write_task()
        self.assertEqual(self.request(data).status, 409)
        self.save("proposed")
        self.assertFalse(self.relation()["accepted"])
        self.assertEqual(manager_delivery.catalog(self.base, "two", "2.0")["requirements"], [])
        (self.root / "settings.json").write_text('{"enabled":false}')
        self.assertEqual(manager_delivery.catalog(self.base, "one"), {"enabled": False, "requirements": []})
        self.assertEqual(self.request().status, 404)

    def test_local_decision_and_material_changes_invalidate_only_affected_scope(self):
        self.save()
        state = self.manager.state("one")
        self.store.publish_decisions("one", "2.0", "run", {"one": {"question": "Q", "answer": "A",
            "requirementIds": ["unrelated"]}}, expected_revision="", catalog_revision=state["revision"])
        self.assertEqual(self.relation()["status"], "confirmed")
        self.store.publish_decisions("one", "2.0", "run", {"one": {"question": "Q", "answer": "A",
            "requirementIds": [self.second]}}, expected_revision=self.store.publication("one", "2.0")["revision"],
            catalog_revision=self.manager.state("one")["revision"])
        self.assertEqual(self.relation()["status"], "stale")
        self.save()
        self.rows[1]["description"] = "触发条件变更"
        self.manager.refresh_source(state["sources"][0]["id"],
            result(self.rows, timestamp="2026-10-21T01:00:00Z"), apply_changes=True)
        self.assertEqual(self.relation()["status"], "stale")

    def test_frozen_package_and_missing_platform_cannot_reuse(self):
        self.task.update(acceptanceMode="device_after_commit", acceptancePlatforms=["android", "ios"])
        self.task["verification"].update(source="device_acceptance", runIds=["android","ios"])
        self.write_task()
        self.save(platforms=["android", "ios"])
        evidence = {"candidate": {"head": self.head}, "release": {"platforms": [
            {"platform": p, "packageTested": True, "device": {"runId": p, "cases": [
                {"index": 0, "status": "passed", "evidence": True}]}} for p in ("android", "ios")]}}
        with patch.object(delivery_console, "task_projection", return_value=evidence):
            self.save("accept")
            self.assertTrue(self.relation()["accepted"])
            device = evidence["release"]["platforms"][0]
            device.update(scenarioPending=True)
            self.assertFalse(self.relation()["accepted"])
            self.assertEqual(self.request(self.payload("accept")).status, 409)
            device.update(scenarioPending=False)
            evidence["release"]["history"] = [{"platform":"android","kind":"regression","id":"retest"}]
            self.assertFalse(self.relation()["accepted"])
            self.save("accept")
            self.assertTrue(self.relation()["accepted"])
            evidence["release"]["history"][0]["state"] = "已撤销"
            self.assertFalse(self.relation()["accepted"])
            evidence["release"]["history"][0].pop("state")
            evidence["release"]["platforms"][1]["device"]["cases"][0]["evidence"] = False
            self.assertFalse(self.relation()["accepted"])
            evidence["release"]["platforms"].pop()
            self.assertFalse(self.relation()["accepted"])
            self.assertEqual(self.request(self.payload("accept")).status, 409)
        self.git("commit", "-q", "--allow-empty", "-m", "next")
        self.assertEqual(self.relation()["status"], "stale")

    def test_shared_approval_invalidated_by_real_source_fields_and_new_blocking_checks(self):
        self.save()
        self.save("accept")
        self.assertTrue(self.relation()["accepted"])
        for mismatch in ({"projectId":"two"}, {"id":"other"}):
            state = self.manager.state("one")
            rows = {r["id"]:r for r in state["requirements"]}
            manager_delivery.resolve(self.manager, "one", rows, repo_root=self.repo,
                                     tasks={self.key:{**self.task, **mismatch}})
            self.assertFalse(rows[self.second]["sharedDelivery"]["accepted"])
            self.assertEqual(rows[self.second]["sharedDelivery"]["status"], "stale")
        for name, update in (("source", {"text": "changed"}), ("sourceRead", {"revision": 2}),
                             ("supplementalMaterials", [{"text": "a new rule"}]),
                             ("execution", {**self.task["execution"], "checkResults": {
                                 "items": [{"route":"blocking", "status":"failed"}]}})):
            with self.subTest(field=name), patch.dict(self.task, {name:update}):
                self.write_task()
                relation = self.relation()
                self.assertFalse(relation["accepted"])
                self.assertEqual(relation["status"], "stale")

    def test_director_suppresses_duplicate_writes_and_only_hands_off_explicit_gaps(self):
        controller = SimpleNamespace(LOCK=RLock(), TASKS={self.key:self.task}, SERVER_SHUTTING_DOWN=Event(),
                                     PROJECT_PROFILE=self.profile, WorkflowError=RuntimeError, safe_log=lambda s,n:s[:n])
        self.store.configure("one", "2.0", enabled=True)
        self.store.select("one", "2.0", self.second, True)
        advance = Mock(return_value={"status":"waiting", "reason":"test", "exists":False})
        analysis = Mock()
        def tick():
            director_scheduler.dispatch_version(controller, self.store, self.manager, "one", "2.0", analysis, advance)
        with patch("delivery_intake.pending", return_value=True):
            tick()
            self.assertIn("聊天成果",self.store.state("one", "2.0")["items"][1]["reason"])
        self.save("proposed")
        tick()
        self.save()
        tick()
        tick()
        self.save("partial", gaps="补下降人群")
        tick()
        advance.assert_not_called()
        analysis.assert_not_called()
        self.save("partial", gaps="补下降人群", dispatchGaps=True)
        with patch.object(director_scheduler, "_planning", return_value=({"_dispatchCommit": self.head}, "", "")):
            tick()
        advance.assert_called_once()
        routed = advance.call_args.args[1]
        self.assertEqual(routed["directorGuidance"]["sharedDelivery"]["gaps"], "补下降人群")
        self.assertIn("仅实施剩余工作", routed["description"])
        self.assertIn(self.key, advance.call_args.kwargs["prerequisites"])

    def test_browser_render_and_stale_query_do_not_mix_projects(self):
        subprocess.run(["node", "-e", """
const assert=require('node:assert/strict'), m=require('./task-manager.js');
const row={id:'r',version:'1',projectId:'one',owner:'<负责人>',title:'<标题>',sharedDelivery:{revision:2,status:'confirmed'}};
const model={projectId:'one',selectedVersion:'1',state:{requirements:[row]}};
const update={requirements:[{...row,sharedDelivery:{...row.sharedDelivery,taskId:'t',accepted:true}}],tasks:[
  {id:'t',candidate:{head:'abc',branch:'feature/1',commit:'abc',registered:true,included:true},
   release:{platforms:[{platform:'ios',packageTested:true,releases:[{channel:'app',published:'yes',enabled:'no'}]}]}}]};
m.attachDelivery(model,'two','1',update);
assert.equal(row.delivery,undefined);
m.attachDelivery(model,'one','1',update);
const status=m.requirementStatus(row,new Map(),'one');
assert.equal(status.accepted,true);
const report=m.renderRows([{requirement:row,status}],'','one',false);
for(const word of ['已确认共同实现','版本历史已包含','iOS 实装包已测','启用 否','共同交付','/delivery?project=one']) assert.ok(report.includes(word));
assert.ok(!report.includes('<负责人>'));
assert.ok(!report.includes('data-new-task'));
m.attachDelivery(model,'one','1',null,'未核对');
assert.equal(m.requirementStatus(row,new Map(),'one').accepted,false);
"""], check=True)


class LocalManagerReadTests(unittest.TestCase):
    def test_task_snapshots_are_authenticated_and_do_not_activate_worker(self):
        with tempfile.TemporaryDirectory() as d:
            root = manager_root(d)
            root.mkdir(parents=True)
            (root / "settings.json").write_text('{"enabled":true}')
            lookup = Mock(side_effect=AssertionError("worker access"))
            def read(auth=True):
                handler = FakeHandler("/api/task-manager/tasks?project=sample", authorized=auth)
                task_manager_http.handle(handler,runtime_base=Path(d),method="GET",mode="hub",token="token",
                                         projects=lambda:[{"id":"sample"}],task_lookup=lookup)
                return handler
            path = Path(d)/"sample/tasks/task1/task.json"
            path.parent.mkdir(parents=True)
            task = {"id":"task1","title":"abc","stage":"verify","git":{"committed":True},
                    "verification":{"approved":False},"sourceText":"private-input"}
            path.write_text(json.dumps(task))
            self.assertEqual(read(False).status,403)
            result = read().result
            self.assertNotIn("private-input",json.dumps(result))
            self.assertFalse(result["tasks"][0]["verification"]["approved"])
            task["verification"]["approved"]=True
            path.write_text(json.dumps(task))
            self.assertTrue(read().result["tasks"][0]["verification"]["approved"])
            path.write_text("{")
            self.assertEqual(read().result["unreadable"],["task1"])
            self.assertFalse(lookup.called)

    def test_initial_load_and_poll_once_each_no_worker_routes(self):
        subprocess.run(["node", "-e", """
const assert=require("node:assert/strict"), manager=require("./task-manager.js");
const elements=new Map(), calls=[];
function element(id) {
 if(!elements.has(id))elements.set(id,{id,value:"",innerHTML:"",textContent:"",hidden:false,open:false,
  classList:{toggle(){}},setAttribute(){},querySelector(){return null},querySelectorAll(){return []},addEventListener(){}});
 return elements.get(id);
}
const doc={hidden:false,getElementById:element,querySelectorAll:()=>[],addEventListener(){}};
const rows=[{id:"other",version:"1.0",title:"wrong"},{id:"r",version:"2.0",title:"right",binding:{projectId:"p",taskId:"task1"}}];
const win={document:doc,location:{href:"http://local/manager?project=p&version=2.0&requirement=r"},history:{replaceState(){}},
 localStorage:{getItem(){return null},setItem(){}},
 setInterval:()=>1,clearInterval(){},addEventListener(){},async fetch(path){
  calls.push(path);let result;
  if(path.endsWith("/context"))result={projects:[{id:"p"}],mode:"hub",sharedDelivery:true,staticTaskState:true};
  else if(path.includes("/state?"))result={sources:[{id:"s"}],requirements:rows.map(r=>({...r}))};
  else if(path==="/api/task-manager/tasks?project=p")result={projectId:"p",tasks:[{id:"task1",stage:"verify",git:{committed:true},verification:{approved:false}}]};
  else if(path.startsWith("/api/delivery/board?"))result={projectId:"p",version:"2.0",tasks:[{id:"task1"}],requirements:rows};
  else throw Error("unexpected "+path);
  return {ok:true,status:200,json:async()=>result};
 }};
const tick=()=>new Promise(resolve=>setImmediate(resolve));
(async()=>{
 const controller=manager.mount(win);await tick();await tick();
 assert.equal(controller.model.selectedRequirement,"r");
 assert.equal(controller.model.entries.get("task1").task.verification.approved,false);
 assert.equal(calls.filter(p=>p.includes("/board?")).length,1);
 await controller.refreshState();await tick();
 assert.equal(calls.filter(p=>p.includes("/board?")).length,2);
 assert.ok(calls.filter(p=>p.includes("/board?")).every(p=>p.includes("version=2.0")));
 assert.ok(calls.every(p=>p.startsWith("/api/task-manager/")||p.startsWith("/api/delivery/board?")));
})().catch(error=>{console.error(error);process.exitCode=1});
"""],check=True)
