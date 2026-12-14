import unittest
from pathlib import Path
import tempfile
from unittest import mock

import stage_reasoning
import prompt_layout


class StageReasoningTests(unittest.TestCase):
    def test_caps_only_expensive_read_calls_and_keeps_implementation(self):
        source = ["codex", "-c", 'model_reasoning_effort="ultra"', "exec", "prompt"]
        for stage in ("review", "blocker-recheck", "version-analysis"):
            self.assertIn('model_reasoning_effort="high"', stage_reasoning.command(source, stage))
        self.assertEqual(stage_reasoning.command(source, "execution"), source)
        self.assertIn('model_reasoning_effort="ultra"', source)
        for configured in (None, "low", "medium", "none", "provider-custom"):
            self.assertEqual(stage_reasoning.effort("review", configured), configured)

    def test_rpc_cap_after_connection_merge_does_not_modify_input(self):
        params = {"effort": "ultra", "model": "configured-model", "threadId": "t"}
        self.assertEqual(stage_reasoning.turn(params, "review"), {**params, "effort": "high"})
        self.assertEqual(params["effort"], "ultra")

    def test_duplicate_cli_effort_is_rejected(self):
        with self.assertRaises(ValueError):
            stage_reasoning.command(["codex", "-c", 'model_reasoning_effort="ultra"',
                                     "--config", 'model_reasoning_effort="high"'], "review")

    def test_inherited_selected_profile_is_capped_without_changing_config(self):
        with tempfile.TemporaryDirectory() as directory:
            config = Path(directory) / "config.toml"
            config.write_text('model_reasoning_effort="medium"\nprofile="background"\n'
                              '[profiles.background]\nmodel_reasoning_effort="ultra"\n')
            original = config.read_bytes()
            environment = {"CODEX_HOME": directory}
            source = ["codex", "exec", "prompt"]
            self.assertEqual(stage_reasoning.inherited_effort(environment), "ultra")
            self.assertEqual(stage_reasoning.command(source, "review", environment=environment),
                             ["codex", "-c", 'model_reasoning_effort="high"', "exec", "prompt"])
            self.assertEqual(stage_reasoning.command(source, "execution", environment=environment), source)
            explicit = ["codex", "-c", 'model_reasoning_effort="low"', "exec"]
            self.assertEqual(stage_reasoning.command(explicit, "review", environment=environment), explicit)
            self.assertEqual(config.read_bytes(), original)

    def test_actual_app_client_caps_after_connection_override_and_preserves_desktop(self):
        import test_controller
        client = test_controller.server.AppServerClient("codex")
        client.reasoning_stage = "review"
        client._inherited_effort = "ultra"
        params = {"threadId": "thread", "effort": "medium"}
        with mock.patch.object(client, "start"), mock.patch.object(client, "_request", return_value={}) as request:
            client._rpc_overrides = {"turn/start": {"effort": "ultra"}}
            client.request("turn/start", params)
            self.assertEqual(request.call_args.args[1]["effort"], "high")
            self.assertEqual(params["effort"], "medium")
            client._rpc_overrides = {}
            client.request("turn/start", {"threadId": "thread"})
            self.assertEqual(request.call_args.args[1]["effort"], "high")
            client.reasoning_stage = "execution"
            client.request("turn/start", params)
            self.assertEqual(request.call_args.args[1]["effort"], "medium")
            client.reasoning_stage = "review"
            client.desktop = True
            client.request("turn/start", {"effort": "ultra"})
            self.assertEqual(request.call_args.args[1]["effort"], "ultra")

    def test_dynamic_materials_and_schema_follow_stable_rules_without_loss(self):
        options = {"structuredOutput": "prompt", "multiAgent": False}
        first = prompt_layout.structured("Skill=/one sha=one\nuser material", {"title": "a"}, options, reader_rules="reader rules")
        second = prompt_layout.structured("Skill=/two sha=two\nuser material", {"title": "b"}, options, reader_rules="reader rules")
        self.assertEqual(first.split("Skill=")[0], second.split("Skill=")[0])
        self.assertTrue(first.startswith("reader rules"))
        self.assertLess(first.index("Skill="), first.index('"title"'))
        material = prompt_layout.TOOL_RULES + "\n<user-supplied-data>"
        self.assertIn(material, prompt_layout.structured(material, {}, options))


if __name__ == "__main__":
    unittest.main()
