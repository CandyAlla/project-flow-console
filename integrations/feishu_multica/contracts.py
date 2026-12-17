"""Validate review artifacts before a batch advances or reports its coverage.

These checks verify identities, coverage and receipts. They do not prove the
semantic quality of the review; an agent's prose is never a completion signal.
"""
from __future__ import annotations

from collections import Counter
from copy import deepcopy
import re
from urllib.parse import urlsplit


_SHA = re.compile(r"[0-9a-fA-F]{40}\Z")
_ID = re.compile(r"[A-Za-z][A-Za-z0-9_.:-]{0,127}\Z")
_RECORD = re.compile(r"rec[A-Za-z0-9]+\Z")
_CONFLICT_ID = re.compile(r"C[0-9]+(?:[.-][0-9]+)*\Z")
_COMMENT_ID = re.compile(r"[A-Za-z0-9_-]{1,128}\Z")
_REQ_READ = {"read", "partial", "failed", "missing_prd"}
_DOC_READ = {"read", "partial", "failed"}
_REQ_REVIEW = {"reviewed", "partial", "failed", "missing_prd", "not_reviewed"}
_DOC_REVIEW = {"reviewed", "partial", "failed", "not_reviewed"}
_COMMENT_STATES = {"posted", "existing", "failed", "unknown", "withheld"}


def _object(value, path):
    if not isinstance(value, dict):
        raise ValueError(f"{path} 必须是对象")
    return value


def _list(value, path):
    if not isinstance(value, list):
        raise ValueError(f"{path} 必须是数组")
    return value


def _text(value, path, *, empty=False, limit=12000):
    if (not isinstance(value, str) or len(value) > limit
            or (not empty and not value.strip()) or "\x00" in value):
        raise ValueError(f"{path} 必须是有效字符串")
    return value


def _texts(value, path, *, unique=True):
    result = [_text(item, f"{path}[{index}]")
              for index, item in enumerate(_list(value, path))]
    if unique and len(set(result)) != len(result):
        raise ValueError(f"{path} 不能重复")
    return result


def _url(value, path):
    _text(value, path, limit=4096)
    try:
        parsed = urlsplit(value)
        valid = (parsed.scheme == "https" and parsed.hostname
                 and parsed.username is None and parsed.password is None
                 and not any(char.isspace() for char in value))
    except ValueError:
        valid = False
    if not valid:
        raise ValueError(f"{path} 必须是 HTTPS 来源链接")
    return value


def _status(value, allowed, path):
    if not isinstance(value, str) or value not in allowed:
        raise ValueError(f"{path} 状态无效")
    return value


def _baseline_rows(value, path):
    rows, seen = [], set()
    for index, raw in enumerate(_list(value, path)):
        item = _object(raw, f"{path}[{index}]")
        for field in ("repository", "ref", "sha", "applicability"):
            _text(item.get(field), f"{path}[{index}].{field}")
        if not _SHA.fullmatch(item["sha"]):
            raise ValueError(f"{path}[{index}].sha 必须是完整 40 位提交 SHA")
        signature = (item["repository"], item["ref"],
                     item["sha"].lower(), item["applicability"])
        if signature in seen:
            raise ValueError(f"{path} 存在重复代码基线")
        seen.add(signature)
        rows.append(signature)
    return set(rows)


def _header(result, review_id, version, stage):
    _object(result, "result")
    _text(review_id, "expected review_id", limit=200)
    _text(version, "expected version", limit=100)
    if type(result.get("schema_version")) is not int or result["schema_version"] != 1:
        raise ValueError("schema_version 必须为整数 1")
    if result.get("review_id") != review_id or result.get("version") != version:
        raise ValueError("审核 ID 或版本与本批次不符")
    if result.get("stage") != stage:
        raise ValueError("审核阶段与预期不符")
    _texts(result.get("limitations"), "limitations", unique=False)
    _text(result.get("summary"), "summary")


def _findings(value, records, urls, *, conflict=False):
    findings = {}
    for index, raw in enumerate(_list(value, "findings")):
        row = _object(raw, f"findings[{index}]")
        identity = _text(row.get("id"), f"findings[{index}].id")
        pattern = _CONFLICT_ID if conflict else _ID
        if not pattern.fullmatch(identity) or identity in findings:
            raise ValueError("问题编号无效或重复")
        _text(row.get("category"), f"findings[{index}].category")
        related = _texts(row.get("record_ids"), f"findings[{index}].record_ids")
        documents = _texts(row.get("document_urls"), f"findings[{index}].document_urls")
        if not related or not set(related).issubset(records):
            raise ValueError("问题必须关联本批次真实需求")
        if not set(documents).issubset(urls):
            raise ValueError("问题包含不属于本批次的 PRD")
        findings[identity] = row
    return findings


def validate_conflict(result, review_id, version, source):
    """Return a copy of a stage-one artifact with locally computed coverage."""
    _header(result, review_id, version, "conflict")
    source = _object(source, "source config")
    query = _object(result.get("query"), "query")
    for field in ("source_url", "table_id", "view_id"):
        expected = _text(source.get(field), f"source.{field}")
        if query.get(field) != expected:
            raise ValueError(f"query.{field} 与配置的来源不符")
    _url(query["source_url"], "query.source_url")
    if type(result.get("table_complete")) is not bool:
        raise ValueError("table_complete 必须明确为布尔值")
    baselines = _baseline_rows(result.get("code_baselines"), "code_baselines")
    requirements, owners = {}, {}
    for index, raw in enumerate(_list(result.get("requirements"), "requirements")):
        row = _object(raw, f"requirements[{index}]")
        record = _text(row.get("record_id"), f"requirements[{index}].record_id")
        if not _RECORD.fullmatch(record) or record in requirements:
            raise ValueError("需求 record_id 无效或重复")
        _text(row.get("title"), f"requirements[{index}].title", empty=True)
        urls = _texts(row.get("prd_urls"), f"requirements[{index}].prd_urls")
        state = _status(row.get("status"), _REQ_READ, f"requirements[{index}].status")
        if (not urls) != (state == "missing_prd"):
            raise ValueError("未填 PRD 的需求必须标 missing_prd，保留覆盖缺项")
        for url in urls:
            _url(url, f"requirements[{index}].prd_urls")
            owners.setdefault(url, set()).add(record)
        requirements[record] = row
    documents = {}
    for index, raw in enumerate(_list(result.get("documents"), "documents")):
        row = _object(raw, f"documents[{index}]")
        url = _url(row.get("url"), f"documents[{index}].url")
        if url in documents or url not in owners:
            raise ValueError("文档 URL 重复或不在需求的 PRD 映射内")
        related = _texts(row.get("record_ids"), f"documents[{index}].record_ids")
        if set(related) != owners[url]:
            raise ValueError("共享 PRD 的需求映射缺失或越界")
        state = _status(row.get("status"), _DOC_READ, f"documents[{index}].status")
        if "revision" not in row or not (row["revision"] is None
                or type(row["revision"]) is int or isinstance(row["revision"], str)):
            raise ValueError("文档 revision 必须记录实际值或 null")
        limits = _texts(row.get("limitations"), f"documents[{index}].limitations", unique=False)
        if state != "read" and not limits:
            raise ValueError("未完整读取的文档须注明具体限制")
        if state == "read" and limits:
            raise ValueError("仍有读取限制的文档不能标为完整 read")
        documents[url] = row
    if set(documents) != set(owners):
        raise ValueError("PRD 列的链接未全部列入文档覆盖清单")
    for row in requirements.values():
        if row["status"] == "read" and any(
                documents[url]["status"] != "read" for url in row["prd_urls"]):
            raise ValueError("关联 PRD 尚未完整读取，需求不能标 read")
    _findings(result.get("findings"), set(requirements), set(documents), conflict=True)
    result = deepcopy(result)
    result["_bridge_validation"] = {
        "table_complete": result["table_complete"],
        "requirements": len(requirements), "documents": len(documents),
        "code_baseline_count": len(baselines),
        "coverage_complete": bool(requirements) and result["table_complete"]
        and bool(baselines) and all(row["status"] == "read" for row in requirements.values())
        and not result["limitations"],
    }
    return result


def validate_prd(result, conflict):
    """Reject missing/foreign coverage, baseline drift and unbacked receipts."""
    _object(conflict, "conflict")
    _header(result, conflict.get("review_id"), conflict.get("version"), "prd")
    if conflict.get("stage") != "conflict":
        raise ValueError("上一阶段必须是 conflict 结果")
    old_baselines = _baseline_rows(conflict.get("code_baselines"), "conflict.code_baselines")
    if _baseline_rows(result.get("code_baselines"), "code_baselines") != old_baselines:
        raise ValueError("第二阶段必须沿用第一阶段的固定代码基线")
    expected_records = {row["record_id"]: row for row in conflict["requirements"]}
    expected_docs = {row["url"]: row for row in conflict["documents"]}
    requirements, documents = {}, {}
    for index, raw in enumerate(_list(result.get("requirement_results"), "requirement_results")):
        row = _object(raw, f"requirement_results[{index}]")
        record = _text(row.get("record_id"), f"requirement_results[{index}].record_id")
        if record in requirements or record not in expected_records:
            raise ValueError("第二阶段需求记录重复或越界")
        _status(row.get("status"), _REQ_REVIEW, f"requirement_results[{index}].status")
        if (not expected_records[record]["prd_urls"]) != (row["status"] == "missing_prd"):
            raise ValueError("未填 PRD 的需求在第二阶段仍须保留为 missing_prd")
        requirements[record] = row
    if set(requirements) != set(expected_records):
        raise ValueError("第二阶段遗漏第一阶段的需求记录")
    for index, raw in enumerate(_list(result.get("document_results"), "document_results")):
        row = _object(raw, f"document_results[{index}]")
        url = _url(row.get("url"), f"document_results[{index}].url")
        if url in documents or url not in expected_docs:
            raise ValueError("第二阶段文档重复或越界")
        _status(row.get("status"), _DOC_REVIEW, f"document_results[{index}].status")
        if "limitations" in row:
            limits = _texts(row["limitations"], f"document_results[{index}].limitations", unique=False)
            if limits and row["status"] == "reviewed":
                raise ValueError("仍有读取限制的文档不能标为完整 reviewed")
        documents[url] = row
    if set(documents) != set(expected_docs):
        raise ValueError("第二阶段遗漏 PRD 列的文档")
    for record, row in requirements.items():
        if row["status"] == "reviewed" and any(
                documents[url]["status"] != "reviewed"
                for url in expected_records[record]["prd_urls"]):
            raise ValueError("需求的关联 PRD 尚未全部审核，不能标 reviewed")
    findings = _findings(result.get("findings"), set(requirements), set(documents))
    original = {row["id"]: row for row in conflict["findings"]}
    mapped = set()
    for identity, finding in findings.items():
        origins = _texts(finding.get("source_finding_ids"), f"findings.{identity}.source_finding_ids")
        if not set(origins).issubset(original) or mapped.intersection(origins):
            raise ValueError("跨阶段问题来源不存在或被重复拆分")
        mapped.update(origins)
        for source_id in origins:
            source = original[source_id]
            if (not set(source["record_ids"]).issubset(finding["record_ids"])
                    or not set(source["document_urls"]).issubset(finding["document_urls"])):
                raise ValueError("合并问题丢失了第一阶段的需求或文档关联")
    if mapped != set(original):
        raise ValueError("第一阶段的问题未全部保留合并或处理记录")
    comments, receipts = {}, set()
    for index, raw in enumerate(_list(result.get("comments"), "comments")):
        row = _object(raw, f"comments[{index}]")
        identity = _text(row.get("finding_id"), f"comments[{index}].finding_id")
        url = _url(row.get("document_url"), f"comments[{index}].document_url")
        if identity not in findings or url not in findings[identity]["document_urls"]:
            raise ValueError("评论目标不属于本批次问题的来源 PRD")
        key = (identity, url)
        if key in comments:
            raise ValueError("同一问题与 PRD 的评论结果重复")
        state = _status(row.get("status"), _COMMENT_STATES, f"comments[{index}].status")
        if "comment_id" not in row or not (row["comment_id"] is None or isinstance(row["comment_id"], str)):
            raise ValueError("comment_id 必须记录实际字符串或 null")
        _text(row.get("reason"), f"comments[{index}].reason", empty=state in {"posted", "existing"})
        if state in {"posted", "existing"}:
            if not isinstance(row["comment_id"], str) or not _COMMENT_ID.fullmatch(row["comment_id"]):
                raise ValueError("评论成功必须有实际 comment_id 回执")
            receipt = (url, row["comment_id"])
            if receipt in receipts:
                raise ValueError("同一评论回执不能重复计算为多个问题")
            receipts.add(receipt)
        comments[key] = row
    expected_comment_pairs = {(identity, url) for identity, finding in findings.items()
                              for url in finding["document_urls"]}
    if set(comments) != expected_comment_pairs:
        raise ValueError("问题缺少评论投递结果；未发送项也必须说明 withheld 原因")
    result = deepcopy(result)
    upstream_incomplete_records = [record for record, row in expected_records.items()
                                   if row["status"] != "read"]
    upstream_incomplete_documents = [url for url, row in expected_docs.items()
                                     if row["status"] != "read"]
    complete = (bool(requirements) and conflict.get("table_complete") is True
                and not upstream_incomplete_records and not upstream_incomplete_documents)
    complete = complete and bool(old_baselines) and all(
        row["status"] == "reviewed" for row in requirements.values())
    complete = complete and not result["limitations"] and not conflict["limitations"]
    result["_bridge_validation"] = {
        "table_complete": conflict.get("table_complete") is True,
        "requirements": len(requirements), "documents": len(documents),
        "code_baseline_count": len(old_baselines),
        "coverage_complete": bool(complete),
        "upstream_limitations": list(conflict["limitations"]),
        "upstream_incomplete_record_ids": upstream_incomplete_records,
        "upstream_incomplete_document_urls": upstream_incomplete_documents,
    }
    return result


def result_summary(result):
    """Summarize verified counts conservatively, including partial delivery."""
    _object(result, "result")
    stage = result.get("stage")
    if stage not in {"conflict", "prd"}:
        raise ValueError("无法汇总未知审核阶段")
    meta = result.get("_bridge_validation") or {}
    complete = meta.get("coverage_complete") is True
    lines = [f"{result.get('version', '')} 版本{'冲突审核' if stage == 'conflict' else 'PRD 审核'}："
             + ("范围覆盖完成" if complete else "部分覆盖／存在待核验项")]
    if stage == "conflict":
        rows, docs = result.get("requirements", []), result.get("documents", [])
        states = Counter(row.get("status") for row in rows)
        doc_states = Counter(row.get("status") for row in docs)
        lines.append(f"需求 {len(rows)} 条；完整读取 {states['read']}，缺 PRD {states['missing_prd']}，"
                     f"有限或失败 {len(rows) - states['read'] - states['missing_prd']}。")
        lines.append(f"PRD {len(docs)} 份；完整读取 {doc_states['read']}，"
                     f"有限或失败 {len(docs) - doc_states['read']}。")
        lines.append(f"冲突及核查事项 {len(result.get('findings', []))} 项；本阶段未发布评论。")
    else:
        rows, docs = result.get("requirement_results", []), result.get("document_results", [])
        states = Counter(row.get("status") for row in rows)
        doc_states = Counter(row.get("status") for row in docs)
        comments = Counter(row.get("status") for row in result.get("comments", []))
        lines.append(f"需求 {len(rows)} 条；完整审核 {states['reviewed']}，缺 PRD {states['missing_prd']}，"
                     f"有限或未完成 {len(rows) - states['reviewed'] - states['missing_prd']}。")
        lines.append(f"PRD {len(docs)} 份；完整审核 {doc_states['reviewed']}，"
                     f"有限或未完成 {len(docs) - doc_states['reviewed']}。")
        lines.append(f"评论：新发 {comments['posted']}，复用 {comments['existing']}，"
                     f"失败 {comments['failed']}，回执不确定 {comments['unknown']}，未发 {comments['withheld']}。")
    if meta.get("table_complete") is not True:
        lines.append("需求表分页未确认完整，以上数量不代表版本全集。")
    if not result.get("code_baselines"):
        lines.append("缺少已固定的代码基线，不能宣称代码冲突检查完整。")
    if meta.get("upstream_incomplete_record_ids") or meta.get("upstream_incomplete_document_urls"):
        lines.append("第一阶段仍有未完整核验的需求或 PRD；第二阶段完成不自动关闭这些冲突检查缺口。")
    limits = list(dict.fromkeys(list(result.get("limitations", []))
                               + list(meta.get("upstream_limitations", []))))
    if limits:
        lines.append(f"材料及范围限制 {len(limits)} 项：" + "；".join(limits[:3])[:1000])
    summary = result.get("summary")
    if isinstance(summary, str) and summary.strip():
        lines.append("审核摘要：" + summary.strip()[:1500])
    return "\n".join(lines)
