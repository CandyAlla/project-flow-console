"""Place controller-owned invariant instructions before per-call evidence."""
from __future__ import annotations

import json


TOOL_RULES = (
    "先实际调用工具核对工作目录与所需文件。"
    "若本地终端工具位于代码执行入口，使用 functions.exec，"
    '在其中 await tools.exec_command({cmd: "pwd"}) 并通过 text(...) 查看结果，'
    "再继续所需检查；不要把未找到直接终端入口误判为没有文件或命令工具。"
    "先实际使用工具完成本轮工作，再生成报告；没有执行的检查不可写成通过。"
)
OUTPUT_RULES = (
    "最终报告必须是符合本次 JSON Schema 的单一 JSON 对象。"
    "不要在最终报告中添加思考标签、Markdown 围栏或其他文字。"
)


def structured(prompt: str, schema: dict, options: dict, *, reader_rules: str = "", require_tools: bool = True) -> str:
    # Never search/replace inside user materials: identical words there are data.
    rules = [reader_rules] if reader_rules else []
    if options["structuredOutput"] == "prompt":
        if require_tools:
            rules.append(TOOL_RULES)
        rules.append(OUTPUT_RULES)
    if not options["multiAgent"]:
        rules.append("本次后台执行仅使用当前代理；不要创建、委派或等待子代理，直接使用本会话工具完成工作。"
                     if require_tools else "本次仅由当前代理独立整理已提供的文字，不调用工具，不创建、委派或等待子代理。")
    if not rules and options["structuredOutput"] != "prompt":
        return prompt
    result = "\n\n".join([*rules, prompt])
    if options["structuredOutput"] == "prompt":
        result += "\n\n本次 JSON Schema：\n" + json.dumps(schema, ensure_ascii=False, separators=(",", ":"))
    return result
