"""Render the optional structured Plan format into Markdown and a static companion page."""

from __future__ import annotations

import copy
from html import escape
import json
import re
import task_rules


def _object(**properties):
    return {"type": "object", "properties": properties, "required": list(properties),
            "additionalProperties": False}


_TEXT = {"type": "string", "minLength": 1, "maxLength": 400}
_ID = {"type": "string", "pattern": "^[a-z][a-z0-9-]{0,39}$"}


def schema(base):
    result = copy.deepcopy(base)
    properties = result["properties"]
    for name in ("markdown", "html"):
        properties.pop(name)
        result["required"].remove(name)
    properties["sections"] = {"type": "array", "minItems": 1, "maxItems": 24,
        "items": _object(title=_TEXT, markdown={"type": "string", "minLength": 1, "maxLength": 24000})}
    properties["flows"] = {"type": "array", "minItems": 1, "maxItems": 8, "items": _object(
        title=_TEXT, entry=_ID,
        nodes={"type": "array", "minItems": 1, "maxItems": 14, "items": _object(
            id=_ID, title=_TEXT, detail=_TEXT,
            kind={"type": "string", "enum": ["step", "decision", "result"]})},
        edges={"type": "array", "maxItems": 32, "items": _object(
            source=_ID, target=_ID, condition=_TEXT)})}
    result["required"] += ["sections", "flows"]
    return result


INSTRUCTION = """返回结构化方案，控制台从同一份结果生成 Markdown 和逻辑验收 HTML。
sections 按项目方案模板给出实施步骤、证据、回归与验收细节，每节填写 title 和 Markdown 正文。
不要在 sections 重复顶层 summary、scope、non_scope、blocking_issues、risks、acceptance 的内容。
flows 给出项目真实的逻辑蓝图。每张图指定入口 entry、步骤或判断或结果节点 nodes，以及带条件的 edges。
同图节点 ID 唯一，从入口可达。判断必须列出至少两条有不同条件的分支，结果节点没有后继。
简单流程按实际节点绘制，复杂流程拆图。待确认的行为明确标注，不补造流程或判断。
只返回 Schema 要求的字段，不生成整页 HTML、样式或第二份方案。"""


def _line(text):
    return " ".join(text.split())


def render(payload, title, companion, *, rules=None):
    """Validate graph semantics without inventing or discarding model-supplied paths."""
    groups = [("摘要", [payload["summary"]]), ("实施前阻塞", payload["blocking_issues"]),
              ("实施范围", payload["scope"]), ("排除范围", payload["non_scope"]),
              ("风险", payload["risks"]), ("验收标准", payload["acceptance"])]
    header = '\n'.join(['---', 'title: ' + json.dumps(title, ensure_ascii=False), 'status: proposed',
                        'companion_html: ' + json.dumps(companion, ensure_ascii=False), '---'])
    md = [header, '# ' + _line(title)]
    html = []
    for label, values in groups:
        if values:
            md.append(f"## {label}\n\n" + "\n".join("- " + _line(value) for value in values))
            html.append(f"<section><h2>{label}</h2><ul>" + "".join(f"<li>{escape(value)}</li>" for value in values) + "</ul></section>")

    for number, flow in enumerate(payload["flows"], 1):
        nodes = {node["id"]: node for node in flow["nodes"]}
        entry = flow["entry"]
        if len(nodes) != len(flow["nodes"]) or entry not in nodes:
            raise ValueError("逻辑蓝图的节点重复或入口不存在。")
        edges = {key: [] for key in nodes}
        predecessors = {key: [] for key in nodes}
        for edge in flow["edges"]:
            source, target = edge["source"], edge["target"]
            condition = _line(edge["condition"])
            if source not in nodes or target not in nodes or not condition:
                raise ValueError("逻辑蓝图包含不存在的节点或空分支说明。")
            edges[source].append((condition, target))
            predecessors[target].append(source)
        order = [entry]
        seen = {entry}
        for key in order:
            node = nodes[key]
            outgoing = edges[key]
            if (not _line(node["title"]) or not _line(node["detail"])
                    or node["kind"] == "decision" and len({label for label, _ in outgoing}) < 2
                    or node["kind"] == "result" and outgoing or node["kind"] != "result" and not outgoing
                    or len(set(outgoing)) != len(outgoing)):
                raise ValueError("逻辑蓝图的节点或分支不完整。")
            for _, target in outgoing:
                if target not in seen:
                    seen.add(target)
                    order.append(target)
        if len(order) != len(nodes) or not _line(flow["title"]):
            raise ValueError("逻辑蓝图存在从入口不可达的节点或缺少标题。")
        exits = [key for key in order if nodes[key]["kind"] == "result"]
        can_finish = set(exits)
        for key in exits:
            for source in predecessors[key]:
                if source not in can_finish:
                    can_finish.add(source)
                    exits.append(source)
        if can_finish != seen:
            raise ValueError("逻辑蓝图存在无法到达结果的分支。")
        md_nodes, html_nodes = [], []
        for key in order:
            node = nodes[key]
            kind = {"step": "步骤", "decision": "判断", "result": "结果"}[node["kind"]]
            label = "入口 · " + kind if key == entry else kind
            md_nodes.append(f"- **{_line(node['title'])}**（{label}） {_line(node['detail'])}")
            links = []
            for condition, target in edges[key]:
                target_name = _line(nodes[target]["title"])
                md_nodes.append(f"  - {condition} → {target_name}")
                links.append(f'<li>{escape(condition)} <span aria-hidden="true">→</span> '
                             f'<a href="#flow-{number}-{escape(target)}">{escape(target_name)}</a></li>')
            branches = '<ul class="branches">' + ''.join(links) + '</ul>' if links else ''
            html_nodes.append(f'<li class="node" id="flow-{number}-{escape(key)}"><small>{label}</small>'
                              f'<h3>{escape(node["title"])}</h3><p>{escape(node["detail"])}</p>{branches}</li>')
        md.append("## 逻辑蓝图 · " + _line(flow["title"]) + "\n\n" + "\n".join(md_nodes))
        html.append(f'<section class="flow"><h2>{escape(flow["title"])}</h2>'
                    f'<ol>{"".join(html_nodes)}</ol></section>')

    for section in payload["sections"]:
        heading, body = _line(section["title"]), section["markdown"].strip()
        if not heading or not body:
            raise ValueError("方案明细包含空标题或正文。")
        md.append(f"## {heading}\n\n{body}")
    if rules and rules.get("status") != "invalid":
        rule_items = "".join(
            f'<li><strong>{escape(rule["id"])} · {escape(rule["statement"])}</strong>'
            f'<p>适用对象 · {escape("、".join(rule["applies_to"]) or "无")}</p>'
            f'<p>排除条件 · {escape("、".join(rule["excludes"]) or "无")}</p>'
            f'<p>预期行为 · {escape(rule["expected_behavior"])}</p></li>'
            for rule in rules["rules"]
        )
        check_items = "".join(
            f'<li><strong>{escape(check["check_id"])} · {escape(check["scope"])}</strong>'
            f'<p>{task_rules.check_responsibility_label(check)} · {"必需" if check["required"] else "非必需"}</p>'
            f'<p>通过标准 · {escape(check["pass_criteria"])}</p></li>'
            for check in rules["checks"]
        )
        html.append(f'<section><h2>持久需求规则</h2><p>版本 {rules["revision"]} · '
                    f'<code>{escape(rules["digest"])}</code></p><ul>{rule_items}</ul>'
                    f'<h3>检查安排</h3><ul>{check_items}</ul></section>')
    # Keep rich implementation detail in the durable Plan. The companion
    # uses the shared scope, branches, risks and acceptance as its projection.
    values = {"title": escape(title), "content": "".join(html)}
    document = re.sub(r"\{\{(title|content)\}\}", lambda match: values[match[1]], _PAGE)
    return "\n\n".join(md), document


_PAGE = """<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>{{title}} · 逻辑验收</title><style>
*{box-sizing:border-box}body{margin:0;background:#f6f4ed;color:#182c24;font:16px/1.65 system-ui,sans-serif;overflow-wrap:anywhere}
main{max-width:66rem;margin:auto;padding:clamp(14px,4vw,40px)}h1,h2,h3,p{margin:0} h1{line-height:1.25}
section{margin:1.4rem 0}li+li{margin-top:.35rem}a{color:inherit;text-underline-offset:.2em}a:focus-visible{outline:2px solid #cba25b}
.flow{padding:clamp(12px,3vw,24px);border-radius:8px;background:#164333;color:#f4fbf6}
.flow>ol{list-style:none;padding:0;margin:1rem 0 0;display:grid;gap:.8rem;grid-template-columns:repeat(auto-fit,minmax(min(100%,16rem),1fr))}
.node{margin:0;border:1px solid #91b6a4;border-radius:5px;padding:12px;scroll-margin-top:1rem}
.node:target{outline:3px solid #f1c775}.node small{color:#c1e2ce}.node h3{font-size:1rem}.node p,.branches{font-size:.9rem}
.branches{margin:.65rem 0 0;padding:0;list-style:none;border-top:1px solid #91b6a4}.branches li{padding-top:.25rem}
@media print{body,.flow{background:#fff;color:#182c24}.node{break-inside:avoid}.node small{color:#182c24}h2{break-after:avoid}main{padding:0}}
</style></head><body><main><h1>{{title}}</h1>{{content}}</main></body></html>"""
