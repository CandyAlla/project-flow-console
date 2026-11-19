from __future__ import annotations

import copy
import json
from pathlib import Path
import unittest
from unittest import mock

import device_automation
import device_model
from test_device_automation import Wire, action
import test_device_model as model_test_fixture


class DeviceModelEvidenceTests(unittest.TestCase):
    """Check the actual visual input boundary, without invoking a model/device."""

    setUp = model_test_fixture.DeviceModelTests.setUp
    model = model_test_fixture.DeviceModelTests.model

    def image_at(self, index: int) -> Path:
        path = self.root / f"observation-{index:03d}.png"
        path.write_bytes(b"synthetic-image-fixture")
        return path

    def prompt_observation(self, call) -> dict:
        return json.loads(call.kwargs["prompt"].split("以下 JSON 是本轮观测数据：\n", 1)[1])

    @staticmethod
    def image_arguments(command: list[str]) -> list[str]:
        return [command[index + 1] for index, item in enumerate(command) if item == "--image"]

    def test_historical_image_mapping_matches_attached_order_and_preserves_all_facts(self) -> None:
        journal = [{"index": index, "path": str(self.image_at(index)), "observed": f"第{index}帧实际可见事实"}
                   for index in range(7)]
        current = self.image_at(7)
        observation = {"case": {"expected": "当前目标画面"}, "step_index": 7, "observations": journal}
        before = copy.deepcopy(observation)
        with self.model() as process:
            decide = device_model.Decider(self.c, "task", self.root)
            decide(observation, current)
            sent = self.prompt_observation(process.call_args)
            paths = self.image_arguments(process.call_args.args[2])
        self.assertEqual(sent["attached_observation_indexes"], [0, 4, 5, 6, 7])
        self.assertEqual(paths, [str(self.image_at(index).resolve()) for index in (0, 4, 5, 6, 7)])
        self.assertEqual(sent["observations"], journal)
        self.assertEqual(observation, before)
        self.assertEqual(len(paths), 5)

    def test_short_history_deduplicates_the_first_image_and_keeps_current_last(self) -> None:
        journal = [{"index": index, "path": str(self.image_at(index)), "observed": f"Visible observation {index}"}
                   for index in range(3)]
        current = self.image_at(3)
        with self.model() as process:
            decide = device_model.Decider(self.c, "task", self.root)
            decide({"step_index": 3, "observations": journal}, current)
            sent = self.prompt_observation(process.call_args)
            paths = self.image_arguments(process.call_args.args[2])
        self.assertEqual(sent["attached_observation_indexes"], [0, 1, 2, 3])
        self.assertEqual(len(paths), len(set(paths)))
        self.assertEqual(paths[-1], str(current.resolve()))

    def test_missing_outside_non_image_and_symlink_history_cannot_be_attached(self) -> None:
        outside = self.root.parent / (self.root.name + "-outside.png")
        outside.write_bytes(b"outside-private-content")
        self.addCleanup(outside.unlink, missing_ok=True)
        link = self.root / "outside-link.png"
        link.symlink_to(outside)
        text = self.root / "notes.txt"
        text.write_text("not an image", encoding="utf-8")
        journal = [
            {"index": 0, "path": str(outside), "observed": "outside"},
            {"index": 1, "path": str(link), "observed": "symlink outside"},
            {"index": 2, "path": str(text), "observed": "non image"},
            {"index": 3, "path": str(self.root / "missing.png"), "observed": "missing"},
        ]
        current = self.image_at(4)
        with self.model() as process:
            decide = device_model.Decider(self.c, "task", self.root)
            decide({"step_index": 4, "observations": journal}, current)
            sent = self.prompt_observation(process.call_args)
            paths = self.image_arguments(process.call_args.args[2])
        self.assertEqual(paths, [str(current.resolve())])
        self.assertEqual(sent["attached_observation_indexes"], [4])
        self.assertNotIn("outside-private-content", json.dumps(sent))

    def test_runner_carries_observed_facts_from_the_frame_actually_seen(self) -> None:
        wire = Wire()
        calls = []
        choices = iter([
            action("tap", observed="首帧中可见首页入口，尚未打开目标页"),
            action("finish", observed="点击后目标页面已显示，页面标题和返回入口均可见"),
        ])

        def decide(observation, image):
            self.assertTrue(image.is_file())
            calls.append(copy.deepcopy(observation))
            return next(choices)

        config = {"appium_url": "http://127.0.0.1:4723", "platform": "android", "device_id": "fixture-1",
                  "app_id": "com.example.fixture", "installed_app_confirmed": True}
        case = {"title": "打开目标页", "steps": ["点击首页入口"], "expected": "目标页面显示", "required": True}
        with mock.patch("device_automation.urllib.request.build_opener", return_value=wire):
            result = device_automation.run_suite(config, [case], self.root, decide)
        self.assertEqual(result["status"], "passed")
        self.assertEqual(calls[0]["observations"], [])
        self.assertEqual(calls[1]["observations"][0]["index"], 0)
        self.assertEqual(calls[1]["observations"][0]["observed"], "首帧中可见首页入口，尚未打开目标页")
        stored = result["cases"][0]["observations"]
        self.assertEqual([item["index"] for item in stored], [0, 1])
        self.assertEqual(stored[-1]["observed"], "点击后目标页面已显示，页面标题和返回入口均可见")
        self.assertTrue(all(Path(item["path"]).is_file() for item in stored))

    def test_real_runner_and_decider_send_previous_and_current_screens_to_second_turn(self) -> None:
        wire = Wire()
        choices = [action("tap", observed="当前截图可见目标入口"), action("finish", observed="目标页面已出现")]
        model_results = [(0, "[]", "")] + [
            (0, json.dumps({"type": "item.completed", "item": {"type": "agent_message", "text": json.dumps(value)}}), "")
            for value in choices
        ]
        config = {"appium_url": "http://127.0.0.1:4723", "platform": "ios", "device_id": "fixture-ios",
                  "app_id": "com.example.fixture", "installed_app_confirmed": True}
        case = {"title": "导航", "steps": ["点击入口"], "expected": "目标页出现", "required": True}
        with mock.patch.object(device_model, "_process", side_effect=model_results) as process, \
                mock.patch("device_automation.urllib.request.build_opener", return_value=wire):
            decide = device_model.Decider(self.c, "task", self.root)
            result = device_automation.run_suite(config, [case], self.root, decide)
        self.assertEqual(result["status"], "passed")
        second_turn = process.call_args_list[2]
        sent = self.prompt_observation(second_turn)
        paths = self.image_arguments(second_turn.args[2])
        self.assertEqual(sent["attached_observation_indexes"], [0, 1])
        self.assertEqual([Path(path).name for path in paths], ["observation-000.png", "observation-001.png"])
        self.assertEqual(sent["observations"][0]["observed"], "当前截图可见目标入口")
        self.assertEqual(len(paths), 2)


if __name__ == "__main__":
    unittest.main()
