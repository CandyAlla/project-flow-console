"""Per-call reasoning caps; never rewrite a user's connection configuration."""
from __future__ import annotations

import json
import os
from pathlib import Path


def inherited_effort(environment: dict | None = None) -> str | None:
    import global_settings
    env = environment if environment is not None else os.environ
    root = Path(env.get("CODEX_HOME") or Path.home() / ".codex").expanduser()
    try:
        config, _ = global_settings._home_config(root)
    except (OSError, ValueError):
        return None
    value = config.get("model_reasoning_effort")
    return value if isinstance(value, str) else None


READ_STAGES = frozenset({
    "blocker-recheck", "blocker_recheck", "blockerRecheck", "review", "version-analysis",
    "discussionPresentation", "discussionReportRepair", "discussionRuleRepair", "checkScopeCorrection",
    "readOnlyReportRepair", "reportSupplement",
})
EXPENSIVE = frozenset({"ultra", "max", "xhigh"})


def effort(stage: str, configured: str | None) -> str | None:
    # Preserve explicitly cheaper/non-reasoning modes and unknown provider modes.
    # high is already the controller's supported version-analysis cap.
    if stage in READ_STAGES and configured in EXPENSIVE:
        return "high"
    return configured


def command(command: list[str], stage: str, *, environment: dict | None = None) -> list[str]:
    result = list(command)
    indices = [index + 1 for index, value in enumerate(result[:-1])
               if value in {"-c", "--config"}
               and result[index + 1].split("=", 1)[0].strip() == "model_reasoning_effort"]
    if len(indices) > 1:
        raise ValueError("推理强度配置重复，未启动模型。")
    if indices:
        index = indices[0]
        configured = result[index].split("=", 1)[1].strip().strip("\"'")
        selected = effort(stage, configured)
        if selected != configured:
            result[index] = "model_reasoning_effort=" + json.dumps(selected)
    elif environment is not None and stage in READ_STAGES:
        configured = inherited_effort(environment)
        selected = effort(stage, configured)
        if selected != configured:
            result[1:1] = ["-c", "model_reasoning_effort=" + json.dumps(selected)]
    return result


def turn(params: dict, stage: str) -> dict:
    result = dict(params)
    if "effort" in result:
        result["effort"] = effort(stage, result["effort"])
    return result
