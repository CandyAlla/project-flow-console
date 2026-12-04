import unittest
from unittest import mock

import supplemental_materials as materials
import test_controller as controller


server = controller.server
BOOK = "https://example.feishu.cn/sheets/Book123"
REWARD = BOOK + "?sheet=reward"


class SupplementalMaterialTests(unittest.TestCase):
    setUp = controller.ControllerTests.setUp
    tearDown = controller.ControllerTests.tearDown
    seed_execution_task = controller.ControllerTests.seed_execution_task

    def seed(self):
        tid = self.seed_execution_task()
        server.TASKS[tid]["source"] = {"type": "text", "text": "原需求"}
        return tid

    def client(self, version="97", cells=None):
        tabs = {"reward": "激励", "interstitial": "插页"}
        values = cells or {"reward": "[row=1] 阶段,ID\n[row=2] 22,", "interstitial": "[row=1] 原插页ID"}
        def read(tid, args, deadline):
            self.assertEqual(args[args.index("--as") + 1], "user")
            self.assertEqual(args[args.index("--spreadsheet-token") + 1], "Book123")
            action = args[1]
            if action == "+workbook-info":
                payload = {"sheets": [{"sheet_id": sheet, "title": title} for sheet, title in tabs.items()]}
            elif action == "+revision-get":
                payload = {"revision": version}
            else:
                self.assertEqual(action, "+csv-get")
                sid = args[args.index("--sheet-id") + 1]
                payload = {"annotated_csv": values[sid], "actual_range": "A1:B2", "sheet_id": sid, "has_more": False}
            return {"ok": True, "identity": "user", "data": payload}
        return read

    def queue(self, tid, note, key):
        with server.mutate_task(tid) as live:
            materials.queue(live, {"id": key, "note": note})

    def test_real_discussion_and_execution_inputs_bind_scope_history_and_review(self):
        tid = self.seed()
        with server.mutate_task(tid) as task:
            task["discussion"]["threadId"] = "original"
        class Captured(Exception):
            pass
        with mock.patch.object(server, "run_lark_source_command", side_effect=self.client()) as cli, \
                mock.patch.object(server, "shared_memory_context", return_value=""), \
                mock.patch.object(server, "run_planning_read", side_effect=Captured) as planning:
            with self.assertRaises(Captured):
                server.continue_discussion_job(tid, {}, BOOK + " " + BOOK)
        ids = [args.args[1] for args in cli.call_args_list if args.args[1][1] == "+csv-get"]
        self.assertEqual(len(ids), 2)
        state = server.get_task_state_copy(tid)["supplementalMaterials"]
        self.assertEqual(len(state["current"]), 2)
        prompt = planning.call_args.args[5]
        self.assertIn("原需求", prompt)
        self.assertIn("sheets/Book123/interstitial", prompt)
        self.assertIn('"revision": "97"', prompt)
        old = server.get_task_state_copy(tid)
        original = state["current"]["sheets/Book123/reward"]
        self.assertFalse(old["verification"]["approved"])
        first_revision = server.commit_business_recheck.requirement_revision(server.DEVICE_CONTROLLER, old)
        guard = server.implementation_adoption_basis(old)

        # Exercise the same preparation and worker preflight as POST execute.
        note = REWARD + " 第22档已补齐，同步说明与原必测用例"
        server.prepare_execution_request(tid, False, feedback=note)
        cells = {"reward": "[row=1] 阶段,ID\n[row=2] 22,final"}
        with mock.patch.object(server, "run_lark_source_command", side_effect=self.client("152", cells)), \
                mock.patch.object(server, "require_director_checkout_base", side_effect=Captured):
            with self.assertRaises(Captured):
                server.execution_job(tid, note)
        current = server.get_task_state_copy(tid)
        state = current["supplementalMaterials"]
        latest = state["current"]["sheets/Book123/reward"]
        self.assertNotEqual(latest["sha256"], original["sha256"])
        self.assertEqual(latest["revision"], "152")
        self.assertEqual(state["current"]["sheets/Book123/interstitial"]["revision"], "97")
        self.assertEqual(state["history"][0]["materials"]["sheets/Book123/reward"], original)
        self.assertNotEqual(guard, server.implementation_adoption_basis(current))
        self.assertNotEqual(first_revision, server.commit_business_recheck.requirement_revision(server.DEVICE_CONTROLLER, current))
        self.assertFalse(current["verification"]["approved"])
        packet = materials.prompt(server.DEVICE_CONTROLLER, current)
        for term in ("生产配置", "工程说明", "原必测用例", "独立审查", latest["sha256"]):
            self.assertIn(term, packet)
        self.assertIn("final", materials._file(server.task_dir(tid), latest["sha256"]).read_text())

    def test_same_input_id_and_revision_reuse_new_revision_acquires_changed_bytes(self):
        tid = self.seed()
        self.queue(tid, REWARD, "input1")
        with mock.patch.object(server, "run_lark_source_command", side_effect=self.client()) as cli:
            task = materials.refresh(server, tid)
            count = cli.call_count
            self.queue(tid, REWARD, "input1")
            materials.refresh(server, tid)
            self.assertEqual(cli.call_count, count)
            self.queue(tid, REWARD, "explicit-resubmission")
            materials.refresh(server, tid)
            new_calls = [c.args[1][1] for c in cli.call_args_list[count:]]
            self.assertIn("+revision-get", new_calls)
            self.assertNotIn("+csv-get", new_calls)
        self.assertEqual(task["supplementalMaterials"]["current"], server.TASKS[tid]["supplementalMaterials"]["current"])
        self.assertFalse(server.TASKS[tid]["supplementalMaterials"].get("history"))

    def test_failed_or_partial_reads_cannot_replace_current_or_launch_model(self):
        tid = self.seed()
        self.queue(tid, REWARD, "original")
        with mock.patch.object(server, "run_lark_source_command", side_effect=self.client()):
            first = materials.refresh(server, tid)["supplementalMaterials"]["current"]
        for fault in ("later_revision", "partial", "wrong_tab", "no_range", "bot", "permission"):
            with self.subTest(fault=fault):
                self.queue(tid, REWARD, fault)
                revision_reads = []
                def broken(tid, args, until):
                    data = self.client("151")(tid, args, until)
                    if args[1] == "+revision-get":
                        revision_reads.append(1)
                        if len(revision_reads) > 1 and fault == "later_revision":
                            data["data"]["revision"] = "152"
                    if args[1] == "+csv-get":
                        if fault == "partial":
                            data["data"]["has_more"] = True
                        if fault == "wrong_tab":
                            data["data"]["sheet_id"] = "interstitial"
                        if fault == "no_range":
                            data["data"].pop("actual_range")
                        if fault == "bot":
                            data["identity"] = "bot"
                        if fault == "permission":
                            raise server.source_reading.failure("document_permission_denied")
                    return data
                with mock.patch.object(server, "run_lark_source_command", side_effect=broken) as cli, \
                        mock.patch.object(server, "run_implementation") as implement, \
                        mock.patch.object(server, "run_app_server_structured") as fast:
                    with self.assertRaisesRegex(server.WorkflowError, "补充材料"):
                        server.quick_execution_job(tid, "")
                    once = cli.call_count
                    with self.assertRaisesRegex(server.WorkflowError, "补充材料"):
                        server.execution_job(tid, "")
                    self.assertEqual(cli.call_count, once, "automatic retries do not re-fetch a failed unchanged input")
                    implement.assert_not_called()
                    fast.assert_not_called()
                task = server.get_task_state_copy(tid)
                self.assertEqual(task["supplementalMaterials"]["current"], first)
                self.assertNotIn(first["sheets/Book123/reward"]["sha256"], materials.prompt(server, task))
                self.assertFalse(task["verification"]["approved"])

    def test_new_input_during_read_and_local_tampering_never_recognize_stale_evidence(self):
        tid = self.seed()
        self.queue(tid, REWARD, "one")
        def supersede(tid, args, deadline):
            if args[1] == "+csv-get":
                self.queue(tid, REWARD, "two")
            return self.client()(tid,args,deadline)
        with mock.patch.object(server, "run_lark_source_command", side_effect=supersede):
            with self.assertRaisesRegex(server.WorkflowError, "变化"):
                materials.refresh(server, tid)
        self.assertFalse(server.TASKS[tid]["supplementalMaterials"].get("current"))
        with mock.patch.object(server, "run_lark_source_command", side_effect=self.client()):
            task = materials.refresh(server, tid)
            record = task["supplementalMaterials"]["current"]["sheets/Book123/reward"]
            path = materials._file(server.task_dir(tid), record["sha256"])
            path.write_text("edited after review")
            with self.assertRaisesRegex(server.WorkflowError, "不可核验"):
                server.commit_business_recheck.requirement_revision(server.DEVICE_CONTROLLER, task)
            self.queue(tid, REWARD, "explicit_refresh")
            materials.refresh(server, tid)
            self.assertNotIn("edited after review", path.read_text())

    def test_selectors_and_identity_do_not_widen_input(self):
        task = {}
        materials.queue(task, {"id":"bad", "note":"https://example.feishu.cn.evil.invalid/sheets/Book123"})
        self.assertNotIn("supplementalMaterials",task)
        for url in (REWARD + "&sheet=other", BOOK + "?range=A1:B3", BOOK + "?sheet="):
            with self.subTest(url=url):
                task = {}
                materials.queue(task, {"id":"bad", "note":url})
                self.assertEqual(task["supplementalMaterials"]["request"]["status"],"invalid")
        tid = self.seed()
        self.queue(tid, REWARD + "&range=A1:B2", "valid")
        with mock.patch.object(server, "run_lark_source_command", side_effect=self.client()) as cli:
            state = materials.refresh(server, tid)["supplementalMaterials"]["current"]
        self.assertEqual(list(state),["sheets/Book123/reward/A1:B2"])
        cell_call = next(c.args[1] for c in cli.call_args_list if c.args[1][1]=="+csv-get")
        self.assertEqual(cell_call[cell_call.index("--range")+1],"A1:B2")

    def test_implementation_and_independent_review_receive_the_same_snapshot(self):
        tid = self.seed()
        with server.mutate_task(tid) as live:
            live["execution"]["result"] = {"changed_files": ["Assets/config.json"],
                                           "docs_backfill": ["Doc/summary.md"],
                                           "manual_cases": [{"title": "第22档", "case_id": "MC-P2RV-07", "required": True}]}
        self.queue(tid, REWARD + " 需要重新核对第22档", "input")
        with mock.patch.object(server, "run_lark_source_command", side_effect=self.client()):
            task = materials.refresh(server, tid)
        record = task["supplementalMaterials"]["current"]["sheets/Book123/reward"]
        packet = materials.handoff(server, task)
        for reference in ("MC-P2RV-07", "Assets/config.json", "Doc/summary.md", "需要重新核对第22档"):
            self.assertIn(reference, packet)
        with mock.patch.object(server, "run_implementation", return_value=({}, "fixture")) as implementation:
            server.run_tracked_implementation(tid, server.worktree_change_snapshot(self.repo), "实施")
        self.assertIn(packet, implementation.call_args.args[1])
        with mock.patch.object(server, "shared_memory_context", return_value=""), mock.patch.object(
                server, "run_codex_structured", return_value=({"verdict": "pass", "summary": "完成", "findings":[]}, "review")) as review:
            server.run_review(tid, changed_files=["README.md"])
        self.assertIn(packet, review.call_args.args[2][-1])
        self.assertIn(record["sha256"], packet)
        self.assertFalse(server.TASKS[tid]["verification"]["approved"])

    def test_cancel_during_read_does_not_publish_any_new_bytes(self):
        tid = self.seed()
        self.queue(tid, REWARD, "original")
        def cancel(tid, args, deadline):
            if args[1] == "+csv-get":
                server.CANCEL_REQUESTED.add(tid)
            return self.client()(tid, args, deadline)
        with mock.patch.object(server, "run_lark_source_command", side_effect=cancel):
            with self.assertRaisesRegex(server.WorkflowError, "停止"):
                materials.refresh(server, tid)
        state = server.get_task_state_copy(tid)
        self.assertFalse(state["supplementalMaterials"].get("current"))
        self.assertFalse(state["verification"]["approved"])

    def test_two_selected_ranges_of_one_revision_remain_available_until_a_newer_revision(self):
        tid = self.seed()
        def read(tid, args, deadline):
            result = self.client(version)(tid, args, deadline)
            if "--range" in args:
                result["data"].update(actual_range=args[args.index("--range") + 1])
            return result
        with mock.patch.object(server, "run_lark_source_command", side_effect=read):
            for version, area in [("1", "A1:B2"), ("1", "C1:D2"), ("2", "C1:D2")]:
                self.queue(tid, REWARD + "&range=" + area, version + area)
                task = materials.refresh(server, tid)
                active = task["supplementalMaterials"]["current"]
                expected = {"C1:D2"} if version == "2" else ({"A1:B2", "C1:D2"} if area == "C1:D2" else {area})
                self.assertEqual({key.rsplit("/", 1)[-1] for key in active}, expected)

    def test_document_supplement_keeps_the_original_requirement_and_user_identity(self):
        tid = self.seed()
        self.queue(tid, "追加资料 https://ex.feishu.cn/docx/Material123", "doc")
        raw = {"ok": True, "identity": "user", "data": {"document": {
            "content": "<title>验收补充</title><h1>配置</h1><p>核对完整配置。</p>", "revision_id": 12}}}
        with mock.patch.object(server, "run_lark_source_command", return_value=raw) as cli:
            task = materials.refresh(server, tid)
        args = cli.call_args.args[1]
        self.assertEqual(args[:2], ["docs", "+fetch"])
        self.assertEqual(args[args.index("--as") + 1], "user")
        self.assertEqual(task["source"]["text"], "原需求")
        record = task["supplementalMaterials"]["current"]["docx/Material123"]
        self.assertEqual(record["revision"], "12")
