"""Resolve submitted version-analysis choices against the report the user saw."""

from __future__ import annotations

import hashlib

from task_manager import ManagerError, _json, _text


def decision_digest(report):
    material = {field: report.get(field) for field in ("decisionBrief", "findings", "questions")}
    return hashlib.sha256(_json(material).encode("utf-8")).hexdigest()


def scheduling_finding(finding):
    saved = {field: finding.get(field, "") for field in ("title", "kind", "explanation", "impact")}
    # A renamed finding, moved code lines or reordered citations can describe
    # the same conflict. A different rule, source or quoted condition needs review.
    evidence = sorted({(ref["kind"], ref["sourceId"], ref["quote"].strip()) for ref in finding.get("evidence") or []})
    if evidence:
        saved["basis"] = hashlib.sha256(_json([saved["kind"], saved["explanation"].strip(),
                                               saved["impact"].strip(), evidence]).encode()).hexdigest()
    return saved


def covers_finding(choice, finding):
    current = scheduling_finding(finding)
    if "basis" in current:
        return any(saved.get("basis") == current["basis"] for saved in choice.get("findings", []))
    return current in choice.get("findings", [])


def scheduling_findings(report, requirement_ids):
    if not isinstance(requirement_ids, list) or any(not isinstance(key, str) for key in requirement_ids):
        raise ManagerError("请选择冲突涉及的需求。")
    scope = set(requirement_ids)
    return [scheduling_finding(finding)
            for finding in (report or {}).get("findings", [])
            if finding.get("kind") in {"rule_conflict", "code_overlap"} and finding.get("certainty") == "confirmed"
            and set(finding.get("requirementIds") or []) == scope]


def _report_questions(report):
    brief = report.get("decisionBrief") or {}
    agenda = brief.get("agenda") if isinstance(brief, dict) else None
    if isinstance(agenda, list) and all(isinstance(item, dict) and isinstance(item.get("title"), str) and item["title"].strip()
                                        and item.get("discussionStage") in {"first", "before_integration", "needs_material"}
                                        for item in agenda):
        for position, item in enumerate(agenda, 1):
            specs = {spec["decisionIndex"]: spec["options"] for spec in item.get("decisionOptions", [])}
            topic_id = item.get("id") or f"agenda-{position}"
            for index, question in enumerate(item.get("decisions", [])):
                context = {"title": item["title"], "question": question, "scenario": item.get("scenario", ""),
                           "requirementIds": item["requirementIds"]}
                yield f"{topic_id}:{index}", context, specs.get(index, []), None
        return

    # Historical pages group questions under each finding with an overlapping
    # requirement. Keep the source question's own recipients for delivery.
    for position, finding in enumerate(report.get("findings", []), 1):
        ids = set(finding["requirementIds"])
        related = ((i, row) for i, row in enumerate(report.get("questions", [])) if ids.intersection(row["requirementIds"]))
        topic_id = finding.get("id") or f"agenda-{position}"
        for index, (source_index, row) in enumerate(related):
            context = {"title": finding["title"], "question": row["question"], "scenario": finding.get("explanation", ""),
                       "requirementIds": row["requirementIds"]}
            yield f"{topic_id}:{index}", context, [], source_index


def resolve_answers(report, submissions):
    if not isinstance(submissions, dict):
        raise ManagerError("请提交这份报告已选择的答案。")
    answers = {}
    legacy_choices = {}
    for key, context, options, source_index in _report_questions(report):
        if key not in submissions:
            continue
        selection = submissions[key]
        if not isinstance(selection, dict) or selection.keys() - {"choice", "note"}:
            raise ManagerError("答案只能包含所选选项或填写的补充答案。")
        choice = selection.get("choice")
        note = _text(selection.get("note", ""), "补充答案", 2000)
        consequence = ""
        if choice == "custom":
            if not note:
                raise ManagerError("请先填写补充答案，或清除这个选择。")
            answer = note
        elif choice == "defer":
            answer = "暂不决定"
        else:
            option = next((option for i, option in enumerate(options) if choice == f"option-{i}"), None)
            if not option:
                raise ManagerError("该选项不在这份报告的问题里，请刷新后核对。")
            answer, consequence = option["label"], option["consequence"]
        if source_index is not None:
            chosen = (choice, answer)
            if legacy_choices.setdefault(source_index, chosen) != chosen:
                raise ManagerError(f"同一个问题「{context['question']}」在不同议题下选择了不同答案，请统一后再同步。")
        answers[key] = {**context, "choice": choice, "note": note if choice == "custom" else "",
                        "answer": answer, "consequence": consequence}
    if submissions.keys() != answers.keys():
        raise ManagerError("选择中含有这份报告没有的问题，请刷新后核对。")
    return answers


def answered_dependency(report, edge, publication):
    endpoints = {edge["prerequisiteId"], edge["dependentId"]}
    question = edge.get("handoffReference")
    contexts = [context for _, context, _, _ in _report_questions(report)
                if context["question"] == question and endpoints <= set(context["requirementIds"])]
    if len(contexts) != 1:
        return False
    context = contexts[0]
    return any(answer.get("question") == question and answer.get("scenario", "") == context["scenario"]
               and set(answer["requirementIds"]) == set(context["requirementIds"])
               and answer.get("choice") != "defer" and answer.get("answer")
               for answer in publication.get("answers", {}).values())
