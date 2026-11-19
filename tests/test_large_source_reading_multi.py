from __future__ import annotations

import json
from pathlib import Path
import unittest

import test_large_source_reading as common
import test_source_read_flow as flow_fixtures


server = common.server


class LargeMultipleSourceReadingTests(unittest.TestCase):
    """Integration coverage for the separate, uncommitted multi-source feature."""

    # Reuse fixtures without inheriting and rediscovering the common suite.
    setUp = common.LargeSourceReadingTests.setUp
    tearDown = common.LargeSourceReadingTests.tearDown
    seed_execution_task = common.LargeSourceReadingTests.seed_execution_task
    seed_source_task = common.LargeSourceReadingTests.seed_source_task
    seed_multi_source_task = flow_fixtures.SourceReadFlowTests.seed_multi_source_task
    read = common.LargeSourceReadingTests.read
    assert_complete_material = common.LargeSourceReadingTests.assert_complete_material
    assert_blocked_safely = common.LargeSourceReadingTests.assert_blocked_safely
    body = staticmethod(common.LargeSourceReadingTests.body)
    response = staticmethod(common.LargeSourceReadingTests.response)

    def test_multiple_large_documents_keep_order_full_bodies_and_original_responses(self) -> None:
        task_id, urls = self.seed_multi_source_task()
        bodies = [self.body("first"), self.body("second")]
        responses = {url: self.response(body) for url, body in zip(urls, bodies)}
        task = self.read(task_id, responses)
        expected = "\n\n---\n\n".join(
            f"# 文档 {index} · 完整需求 {label}\n\n来源：{url}\n\n{body}"
            for index, (label, url, body) in enumerate(zip(("first", "second"), urls, bodies), 1)
        )
        self.assert_complete_material(task, expected)
        self.assertEqual(task["sourceRead"]["snapshot"]["urls"], urls)
        for document, url, body in zip(task["sourceRead"]["documents"], urls, bodies):
            self.assertEqual(document["status"], "ready")
            original = json.loads(Path(document["materialPath"]).read_text(encoding="utf-8"))
            self.assertEqual(original["rawResults"]["document"], responses[url])
            self.assertEqual(original["body"], body)

        # Per-document failure state belongs to multi-source integration. A
        # failing second document must retain the first original and its tail.
        task_id, urls = self.seed_multi_source_task()
        task = self.read(task_id, {
            urls[0]: self.response(bodies[0]),
            urls[1]: self.response("<title>" + common.SECRET + "</title><p>unclosed"),
        })
        self.assert_blocked_safely(task_id, "document_xml_invalid")
        self.assertEqual(task["sourceRead"]["documents"][0]["status"], "ready")
        failed = task["sourceRead"]["documents"][1]
        self.assertEqual(failed["status"], "blocked")
        self.assertEqual(failed["errorCode"], "document_xml_invalid")
        self.assertEqual(task["sourceRead"]["snapshot"]["coverage"], "partial")
        self.assertIn(bodies[0], server.source_snapshot_path(task).read_text(encoding="utf-8"))
        material_path = Path(task["sourceRead"]["documents"][0]["materialPath"])
        original = json.loads(material_path.read_text(encoding="utf-8"))
        self.assertEqual(original["body"], bodies[0])
        self.assertEqual(original["rawResults"]["document"], self.response(bodies[0]))


if __name__ == "__main__":
    unittest.main()
