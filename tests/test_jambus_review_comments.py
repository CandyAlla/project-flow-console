"""Offline Lark reader fixtures. No credentials or network are required."""
import json
import unittest
from unittest.mock import Mock, patch

import lark_source
import source_reading
import task_manager_analysis as analysis
import test_source_read_flow as flow


URL = "https://example.feishu.cn/wiki/PrdA"


def response(**data):
    return {"ok": True, "identity": "user", "data": data}


def document(**extra):
    return response(document=dict(document_id="DocA", revision_id=7,
                                  content="<title>激励后冷却</title><p id='p1'>只累计前台时间</p>", **extra))


def page(rows, more="", **fields):
    return response(items=rows, file_type="docx", file_token="DocA", has_more=bool(more), page_token=more, **fields)


def reply(rid, text, author="user_private", **fields):
    return dict(user_id=author, reply_id=rid, create_time=rid, **fields,
                content=dict(elements=[dict(text_run=dict(text=text))]))


def thread(cid="101", text="重启后继续计时"):
    return dict(comment_id=cid, extra=dict(content_anchor_id="p1"), is_solved=True,
                reply_list=dict(replies=[reply("9", text, user_type="user"),
                                         reply("8", "重启后计时吗？", "bot_private", user_type="bot")]))


def snapshot(material):
    return source_reading.validate_snapshot(
        dict(type="link", reader="lark_cli", url=URL),
        {key: material[key] for key in source_reading.PAYLOAD_FIELDS}, method="automated", read_at="T")


class ReviewCommentsTests(unittest.TestCase):
    def read(self, *responses, url=URL):
        self.call = Mock(side_effect=responses)
        return lark_source.fetch_document(url, self.call, review_comments=True)

    def test_two_pagination_levels_root_identity_order_and_privacy(self):
        first = dict(comment_id="100", has_more=True, is_solved=True,
                     relation={"relation": json.dumps({"key": {"positionInfo": {"blockID": "p1"}}})})
        original = document(reference_map={"comments": {"c1": {
            "data": '<comment comment-id="100"><msg>仅有反应<reaction key="DONE"/></msg></comment>'}}})
        out = self.read(original, page([first], "thread_cursor"),
                        page([reply("12", "继续计时"), reply("10", "首条", "root_private")],
                             "reply_cursor", comment_id="100"),
                        page([reply("11", "先暂停", "root_private")], comment_id="100"),
                        page([thread(text="<script>提问</script>")]))
        commands = [entry.args[0] for entry in self.call.call_args_list[1:]]
        self.assertTrue(all(lark_source.is_comment_read(cmd) for cmd in commands))
        self.assertEqual(commands[0], ["drive", "+list-comments", "--token", "DocA", "--type", "docx",
                                       "--solved-status", "all", "--need-relation", "--as", "user"])
        self.assertEqual(commands[1][6:8], ["--comment-id", "100"])
        self.assertEqual(commands[2][-4:-2], ["--page-token", "reply_cursor"])
        self.assertEqual(commands[3][-4:-2], ["--page-token", "thread_cursor"])
        self.assertEqual(out["missingAttachments"], [])
        self.assertIn("DONE", out["body"])
        self.assertNotIn("<script>", out["body"])
        for secret in ("_private", "thread_cursor", "reply_cursor"):
            self.assertNotIn(secret, json.dumps(out))
        first, second = json.loads(out["body"].splitlines()[-1])
        self.assertEqual(first["block_id"], "p1")
        self.assertTrue(first["is_solved"])
        self.assertEqual(first["root"]["text"], "首条")
        self.assertEqual([r["text"] for r in first["replies"]], ["先暂停", "继续计时"])
        self.assertEqual([r["author"] for r in first["replies"]], ["原帖作者", "其他作者"])
        self.assertEqual(second["root"]["author"], "机器人")
        self.assertEqual(second["replies"][0]["author"], "用户")
        self.assertNotIn("approved", first)

    def test_terminal_cursor_and_root_only_are_not_next_page_or_answer(self):
        # The CLI may supply a nonempty page_token on the final page at both levels.
        cards = page([dict(comment_id="101", has_more=True, is_solved=False)])
        replies = page([reply("10", "退出后呢？")], comment_id="101")
        for result in (cards, replies):
            result["data"]["page_token"] = "terminal"
        material = self.read(document(), cards, replies)
        self.assertEqual(self.call.call_count, 3)
        self.assertEqual(material["missingAttachments"], [])
        item, = json.loads(material["body"].splitlines()[-1])
        self.assertEqual(item["root"]["author"], "原帖作者")
        self.assertEqual(item["replies"], [])
        self.assertFalse(item["is_solved"])

    def test_same_document_revision_changed_reply_invalidates_frozen_material(self):
        a = snapshot(self.read(document(), page([thread()])))
        b = snapshot(self.read(document(), page([thread(text="退出后清零")])))
        self.assertNotEqual(a["digest"], b["digest"])
        self.assertNotEqual(analysis.document_material_fingerprint([a]), analysis.document_material_fingerprint([b]))
        no_comments = self.read(document(), page([]))
        self.assertEqual(no_comments, lark_source.fetch_document(URL, Mock(return_value=document())))

    def test_truncated_reply_list_is_replaced_with_matching_full_thread(self):
        card = thread(text="截断文本")
        card["reply_list"]["truncated"] = True
        full = page([reply("8", "问题", comment_id=101), reply("9", "完整回复", comment_id="101")],
                    comment_id="101")
        result = self.read(document(), page([card]), full)
        self.assertEqual(self.call.call_args.args[0][6:8], ["--comment-id", "101"])
        self.assertEqual(result["missingAttachments"], [])
        self.assertIn("完整回复", result["body"])
        self.assertNotIn("截断文本", result["body"])
        for detail in (page([reply("8", "错帖", comment_id="102")], comment_id="101"),
                       page([], truncated=True, comment_id="101")):
            result = self.read(document(), page([card]), detail)
            self.assertIn("未能完整复核", result["missingAttachments"][0])
            self.assertNotIn("截断文本", result["body"])

    def test_explicit_wrong_thread_missing_content_and_nontext_are_not_results(self):
        for fields in ({"comment_id": "102"}, {"content": None}, {"content": {}},
                       {"content": {"elements": []}},
                       {"content": {"elements": [{"type": "reaction", "text": "DONE"}]}},
                       {"content": {"elements": [{"type": "image", "image": {"token": "private"}}]}}):
            with self.subTest(case=fields):
                card = thread(text="不能用的回复")
                card["reply_list"]["replies"][0].update(fields)
                result = self.read(document(), page([card]))
                self.assertIn("未能完整复核", result["missingAttachments"][0])
                self.assertEqual(result["body"], document()["data"]["document"]["content"])

    def test_incomplete_or_mismatched_threads_never_replace_snapshot(self):
        stale = document(reference_map={"comments": {"c1": {"data": '<comment comment-id="101"></comment>'}}})
        wrong_token = page([thread()])
        wrong_token["data"]["file_token"] = "Other"
        partial = page([dict(comment_id="101", has_more=True)])
        for responses in (
            (stale, page([])), (stale, wrong_token), (stale, page([thread(), thread()])),
            (stale, page([thread()], "repeat"), page([], "repeat")),
            (stale, partial, page([reply("10", "错帖")], comment_id="102")),
            (stale, {**page([thread()]), "identity": "bot"}),
            (stale, source_reading.SourceReadError("PRIVATE_CREDENTIAL")),
            (stale, page([dict(comment_id="--output", has_more=True)])),
            (stale, page([], "--unsafe")),
        ):
            with self.subTest(case=str(responses)[-60:]):
                out = self.read(*responses)
                self.assertEqual(out["body"], lark_source.fetch_document(URL, Mock(return_value=stale))["body"])
                self.assertIn("未能完整复核", out["missingAttachments"][0])
                self.assertNotIn("PRIVATE_CREDENTIAL", str(out))
                self.assertTrue(source_reading.snapshot_ready(snapshot(out)))
                self.assertFalse(source_reading.snapshot_ready(snapshot(out), attachment_policy="required"))
        self.read(document(), url="https://example.feishu.cn/docx/Other")
        self.call.assert_called_once()

    def test_comment_allowlist_rejects_unexpected_commands_and_options(self):
        valid = ["drive", "+list-replies", "--token", "DocA", "--type", "docx",
                 "--comment-id", "250", "--as", "user"]
        self.assertTrue(lark_source.is_comment_read(valid))
        for bad in ([], ["drive"], ["drive", "+add-comment", *valid[2:]], valid[:-1] + ["bot"],
                    valid[:-2] + ["--output", "file", "--as", "user"],
                    valid[:-2] + ["--page-token", "--help", "--as", "user"]):
            self.assertFalse(lark_source.is_comment_read(bad))

    def test_version_reader_only_jambus_and_cancellation_propagates(self):
        def raw(payload):
            return 0, json.dumps(payload).encode(), b""
        with patch.object(analysis.shutil, "which", return_value="mock-lark"), patch.object(analysis, "_run_process") as run:
            context = analysis.RunContext()
            context.project_id = "pawdoku"
            run.side_effect = [raw(document())]
            generic = analysis._read_document(URL, context)
            run.assert_called_once()
            context.project_id = "jambus"
            run.side_effect = [raw(document()), raw(page([thread()]))]
            jam = analysis._read_document(URL, context)
            self.assertIn("重启后继续计时", jam["body"])
            self.assertEqual(generic["body"], document()["data"]["document"]["content"])
            run.side_effect = [raw(document()), analysis.AnalysisCancelled()]
            with self.assertRaises(analysis.AnalysisCancelled):
                analysis._read_document(URL, context)
            run.side_effect = [raw(document()), analysis.AnalysisError("timeout")]
            self.assertTrue(analysis._read_document(URL, context)["missingAttachments"])


class ReviewCommentTaskTests(unittest.TestCase):
    seed_execution_task = flow.SourceReadFlowTests.seed_execution_task
    seed_source_task = flow.SourceReadFlowTests.seed_source_task
    tearDown = flow.SourceReadFlowTests.tearDown

    def setUp(self):
        parser = lark_source.fetch_document
        flow.SourceReadFlowTests.setUp(self)
        real = patch.object(flow.server.lark_source, "fetch_document", parser)
        real.start()
        self.addCleanup(real.stop)

    def test_jambus_dispatched_snapshot_matches_version_read_and_is_reloaded_explicitly(self):
        server = flow.server
        task_id = self.seed_source_task("lark_cli")
        with server.mutate_task(task_id) as task:
            task["source"]["url"] = URL
        material = [document(), page([thread()])]
        expected = snapshot(lark_source.fetch_document(URL, Mock(side_effect=material), review_comments=True))
        with patch.object(server, "PROJECT_ID", "jambus"), patch.object(
                server, "run_lark_source_command", side_effect=material + [document(), page([thread(text="改为清零")])]) as read:
            server.source_read_job(task_id)
            original = server.get_task_copy(task_id)
            self.assertEqual(original["sourceRead"]["snapshot"]["digest"], expected["digest"])
            first = server.source_snapshot_path(original)
            self.assertIn(str(first), server.source_prompt(original))
            self.assertIn("重启后继续计时", first.read_text())
            self.assertEqual(read.call_count, 2)
            server.source_read_job(task_id)
            changed = server.get_task_copy(task_id)
            second = server.source_snapshot_path(changed)
            self.assertNotEqual(first, second)
            self.assertIn("改为清零", second.read_text())
            self.assertNotIn("改为清零", first.read_text())
            with self.assertRaises(server.WorkflowError):
                server.require_source_applied(changed)
