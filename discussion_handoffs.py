"""Observe questions published to the console and technical checks assigned in clarification."""
from __future__ import annotations

import copy
import hashlib
import json
import re
import uuid

import handoff_timing
import recovery_issue_identity
import workflow_gates


def _basis(context):
    return {"head": context.get("head"), "code_digest": context.get("changesDigest") or context.get("head")}


def _questions(report):
    return [{"issueId": "question:" + item["id"], "check": {"check_id": item["id"], "scope": item["question"]}}
            for item in report.get("questions") or []
            if isinstance(item, dict) and isinstance(item.get("id"), str) and item["id"]
            and isinstance(item.get("question"), str) and item["question"]]


def remaining_lookups(report, issues, *, answered_ids=()):
    """Narrow the next read to unverified questions and locally actionable blockers."""
    def text(value):
        return isinstance(value, str) and bool(value.strip())

    checks = {}
    ambiguous = set()
    check_rows = [c for c in report.get("technical_checks") or [] if isinstance(c, dict)]
    for check in check_rows:
        key = check.get("id")
        if not text(key) or key in checks:
            ambiguous.add(key)
        checks[key] = check
    external = {key for key, c in checks.items() if c.get("status") == "blocked"
                and key not in ambiguous and c.get("followup_owner") == "external_input" and text(c.get("next_action"))
                and any(text(ref) for ref in c.get("evidence") or [])}
    lookups = []
    for question in report.get("questions") or []:
        if not isinstance(question, dict):
            lookups.append(str(question))
            continue
        item = question.get("evidence_review") or {}
        if not isinstance(item, dict):
            item = {}
        ids = item.get("technical_check_ids") or []
        supported = bool(ids) and all(key in checks and key not in ambiguous and any(text(ref) for ref in checks[key].get("evidence") or [])
                                      and (checks[key].get("status") in {"verified", "pending_verification"}
                                           or key in external) for key in ids)
        supported = supported or (ids == [] and text(item.get("no_technical_dependency")))
        if (question.get("id") in answered_ids or not supported or not text(item.get("requirement"))
                or not text(item.get("prior_answers")) or item.get("remaining_lookup") != ""):
            lookups.append(item.get("remaining_lookup") or question.get("question") or question.get("title")
                           or question.get("id") or "核对未说明的问题")
    for issue in issues:
        identity = re.split(r"[:：]", issue, maxsplit=1)[0].strip()
        if identity not in external:
            lookups.append(issue)
    for check in check_rows:
        if check.get("id") in ambiguous and check.get("status") == "blocked":
            lookups.extend(value for value in [check.get("next_action") or check.get("finding")] if text(value))
    return list(dict.fromkeys(lookups))


def _technical(report, status):
    return [{"issueId": "clarification:" + item["id"],
             "check": {"check_id": item["id"], "scope": item.get("title") or item["id"]}}
            for item in report.get("technical_checks") or []
            if isinstance(item, dict) and isinstance(item.get("id"), str) and item["id"]
            and item.get("status") == status and (status != "verified" or any(
                isinstance(ref, str) and ref.strip() for ref in item.get("evidence") or []))]


def _text_issue(kind, text):
    return {"issueId": recovery_issue_identity.check_identity(kind, text),
            "check": {"check_id": kind, "scope": text}}


def _unstructured(report):
    known = {item["check"]["check_id"] for item in _technical(report, "blocked") + _questions(report)}
    questions = {item["check"]["scope"] for item in _questions(report)}
    return [_text_issue("澄清阻塞", text) for text in workflow_gates.discussion_blocking_issues({"result": report})
            if re.split(r"[:：]", text, maxsplit=1)[0].strip() not in known and text not in questions]


def plan_gaps(task, context, issues, at, assignment=None):
    """A subsequent discussion receives these exact Plan gaps in its actual prompt."""
    markdown = (task.get("plan") or {}).get("markdown")
    if not issues or not isinstance(markdown, str) or not markdown:
        return
    basis = dict(_basis(context), plan_digest=hashlib.sha256(markdown.encode()).hexdigest())
    gaps = [_text_issue("方案阻塞", text) for text in issues]
    if assignment:
        handoff_timing.dispatch(task, basis, gaps, "clarification", assignment, at)
    else:
        handoff_timing.detect(task, basis, gaps, at)


def published(task, context, at, technical_dispatch=None):
    discussion = task["discussion"]
    report = discussion["result"]
    if technical_dispatch:
        handoff_timing.ready(task, technical_dispatch, _technical(report, "verified"), at)
    questions = _questions(report)
    basis = _basis(context)
    handoff_timing.detect(task, basis, questions + _technical(report, "blocked") + _unstructured(report), at)
    if questions:
        publication = str(uuid.uuid4())
        # Publication means the answer form was made available to the product owner.
        discussion["questionPublication"] = publication
        handoff_timing.dispatch(task, basis, questions, "product", publication, at)
    else:
        discussion.pop("questionPublication", None)


def answers_received(task, answers, at, publication, submission):
    discussion = task.get("discussion") or {}
    current = discussion.get("questionPublication")
    if not submission or not current or publication != current:
        return
    matched = [issue for issue in _questions(discussion.get("result") or {})
               if isinstance(answers.get(issue["check"]["check_id"]), str)
               and answers[issue["check"]["check_id"]].strip()]
    handoff_timing.ready(task, current, matched, at)
    for row in (task.get("execution") or {}).get("blockerHandoffs") or []:
        if row.get("evidenceDispatchId") != current or row.get("resumedAt"):
            continue
        answer = answers.get(row["checkId"])
        if isinstance(answer, str) and answer.strip() and row.get("evidenceSubmissionId") != submission:
            row.update(evidenceReadyAt=at, evidenceSubmissionId=submission)


def validate_answers(discussion, answers, publication, choices):
    current = discussion.get("questionPublication")
    if publication and publication != current:
        raise ValueError("待答问题已经更新，请核对当前选项后重新提交回答。")
    for question in (discussion.get("result") or {}).get("questions") or []:
        if not isinstance(question, dict) or question.get("id") not in answers:
            continue
        options = question.get("options") or []
        if not any(option.get("conditional_delivery") for option in options):
            continue
        key = question["id"]
        if not current or current != publication or not isinstance(choices, dict) or key not in choices:
            raise ValueError("条件开工的范围和最终复验需要在当前问题中明确选择。")
        if choices[key] == "__custom__" and isinstance(answers[key], str) and answers[key].strip():
            if answers[key].strip() in {option.get("label") for option in options if option.get("conditional_delivery")}:
                raise ValueError("请勾选含完整范围和最终复验的条件选项，或写清自定义交付边界。")
            continue
        matches = [option for option in options if option.get("value") == choices[key]]
        if len(matches) != 1:
            raise ValueError("条件开工选项已变化，请核对后重新选择。")
        choice = matches[0]
        expected = choice["label"]
        condition = choice.get("conditional_delivery")
        if condition:
            expected += f"（先做范围：{condition['scope']}；最终复验：{condition['final_check']}）"
        if answers[key] != expected:
            raise ValueError("提交的回答与当前选项的范围或最终复验不一致，请重新核对。")


def conditional_terms(discussion):
    """Bind an answer across publications only while its business terms stay identical."""
    terms = {}
    for q in (discussion.get("result") or {}).get("questions") or []:
        if isinstance(q, dict) and q.get("id") and any(o.get("conditional_delivery") for o in q.get("options") or []):
            choices = [{key: option.get(key) for key in ("value", "label", "outcome", "conditional_delivery")}
                       for option in q["options"]]
            offer = [q.get("question"), q.get("context"), sorted(choices, key=lambda option: str(option["value"]))]
            terms[q["id"]] = hashlib.sha256(json.dumps(offer, sort_keys=True, ensure_ascii=False).encode()).hexdigest()
    return terms


def answered_ids(discussion, historical_ids):
    terms = conditional_terms(discussion)
    published = discussion.get("questionPublication")
    answered = set(historical_ids) - terms.keys()
    for msg in discussion.get("messages") or []:
        if msg.get("role") != "user":
            continue
        for key, value in (msg.get("answers") or {}).items():
            if key in terms and isinstance(value, str) and value.strip() and (
                (published and msg.get("questionPublication") == published)
                or (msg.get("conditionalTerms") or {}).get(key) == terms[key]
            ):
                answered.add(key)
    return answered


def preserve_conditional_choices(discussion, report):
    """A read can discover final inputs, but cannot authorize partial delivery."""
    old = discussion.get("result") or {}
    previous = [q for q in old.get("questions") or [] if isinstance(q, dict) and q.get("id")
                and any(option.get("conditional_delivery") for option in q.get("options") or [])]
    if not previous:
        return report
    answered = answered_ids(discussion, [])
    new_questions = list(report.get("questions") or [])
    old_checks = old.get("technical_checks") or []
    new_checks = list(report.get("technical_checks") or [])
    for question in previous:
        key = question["id"]
        if key in answered or any(q.get("id") == key and any(option.get("conditional_delivery")
                                  for option in q.get("options") or []) for q in new_questions):
            continue
        ids = (question.get("evidence_review") or {}).get("technical_check_ids") or []
        materials = [c for c in old_checks if c.get("id") in ids and c.get("status") == "blocked"
                     and c.get("followup_owner") == "external_input"]
        def verified(before):
            matches = [c for c in new_checks if c.get("id") == before["id"]]
            return (len(matches) == 1 and matches[0].get("status") == "verified"
                    and any(ref.strip() and ref not in (before.get("evidence") or [])
                            for ref in matches[0].get("evidence") or []))
        if materials and all(verified(c) for c in materials):
            continue
        new_questions = [q for q in new_questions if q.get("id") != key]
        new_questions.append(copy.deepcopy(question))
        for check in old_checks:
            if check.get("id") in ids and not any(c.get("id") == check["id"] for c in new_checks):
                new_checks.append(copy.deepcopy(check))
    return {**report, "questions": new_questions, "technical_checks": new_checks}


def continued(task, context, answers, at, submission=None):
    discussion = task["discussion"]
    basis = _basis(context)
    # A queued submission may have been cancelled before its answers entered
    # the conversation. Only the round actually consuming those answers resumes it.
    ids = {row["issueId"] for row in (task.get("execution") or {}).get("blockerHandoffs") or []
           if row.get("producer") == "product" and submission and row.get("evidenceSubmissionId") == submission
           and row.get("evidenceDispatchId") == discussion.get("questionPublication")
           and isinstance(answers.get(row["checkId"]), str) and answers[row["checkId"]].strip()}
    handoff_timing.resume(task, basis, "discussion", at, issue_ids=ids)
    resumed(task, context, "discussion", at)
    # If the checkout has moved since publication, the old checks have no
    # confirmed binding to this run. A fresh report can establish a new one.
    if _basis(discussion.get("codeContext") or {}) != basis:
        return None
    report = discussion.get("result") or {}
    checks = _technical(report, "blocked") + _unstructured(report)
    if checks:
        assignment = str(uuid.uuid4())
        handoff_timing.dispatch(task, basis, checks, "clarification", assignment, at)
        return assignment
    return None


def resumed(task, context, phase, at):
    ids = {row["issueId"] for row in (task.get("execution") or {}).get("blockerHandoffs") or []
           if row.get("producer") == "clarification" and row.get("evidenceReadyAt") and not row.get("resumedAt")}
    if ids:
        handoff_timing.resume(task, _basis(context), phase, at, issue_ids=ids)
