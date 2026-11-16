"""从结构化决策归因，并限定候选策略可执行的范围。"""

from __future__ import annotations

from typing import Literal

Cause = Literal["retrieval", "intent", "generation", "knowledge_gap", "routing", "compliance", "ticket_extraction"]

_EFFECTS = {
    "retrieval": ("skill", "query_expansion"),
    "knowledge_gap": ("skill", "query_expansion"),
    "generation": ("hook", "safety_review"),
    "compliance": ("hook", "safety_review"),
    "intent": ("hook", "safety_review"),
    "routing": ("rule", "routing_review"),
    "ticket_extraction": ("rule", "routing_review"),
}
_ANSWER_INTENTS = ("policy", "guide")
_DRAFT_INTENTS = ("complaint", "report", "help", "suggestion", "praise")
_EFFECT_INTENTS = {
    "query_expansion": _ANSWER_INTENTS,
    "safety_review": _ANSWER_INTENTS,
    "routing_review": _DRAFT_INTENTS,
}
_TERMS = {
    "policy": ["政策依据", "现行政策"],
    "guide": ["办事指南", "办理流程"],
    "both": ["政策依据", "办事指南"],
}
_ALLOWED_TERMS = frozenset({term for terms in _TERMS.values() for term in terms} | {"申请材料"})


def validated_payload(effect: str | None, payload: object) -> dict | None:
    """验证持久化策略的数据形状及词表，再由 Harness 按可信范围执行。"""
    if not isinstance(payload, dict) or effect not in _EFFECT_INTENTS:
        return None
    keys = {"intents", "terms"} if effect == "query_expansion" else {"intents"}
    if set(payload) != keys:
        return None
    intents = payload["intents"]
    allowed_intents = _EFFECT_INTENTS[effect]
    if not _bounded_list(intents, allowed_intents, len(allowed_intents)):
        return None
    clean = {"intents": list(intents)}
    if effect == "query_expansion":
        terms = payload["terms"]
        if not _bounded_list(terms, _ALLOWED_TERMS, 2):
            return None
        clean["terms"] = list(terms)
    return clean


def _bounded_list(values: object, allowed, maximum: int) -> bool:
    return (
        isinstance(values, list) and 1 <= len(values) <= maximum
        and all(isinstance(value, str) and value in allowed for value in values)
        and len(set(values)) == len(values)
    )


def infer_causes(trace: dict) -> dict[Cause, str]:
    """归因为待核对的线索。无证据本身无法区分召回遗漏和知识缺口。"""
    result = trace.get("decision", {})
    reason = result.get("reason")
    if reason in {"timeout", "dependency_failure", "closed", "urgent", "out_of_scope", "chitchat"}:
        return {}
    if reason in {"compliance", "postcheck", "verification_failed"}:
        return {"compliance": "verification_or_compliance_block"}
    if reason == "low_confidence":
        return {"intent": "low_confidence"}
    if reason in {"no_evidence", "unverified"}:
        return {"retrieval": "no_verified_evidence", "knowledge_gap": "no_verified_evidence"}
    if result.get("action") == "draft":
        route = result.get("route") or {}
        inferred: dict[Cause, str] = {}
        if trace.get("has_missing_fields") is True:
            inferred["ticket_extraction"] = "incomplete_draft"
        if route.get("status") in {"unverified", "overlap"}:
            inferred["routing"] = "unverified_route"
        return inferred
    if result.get("action") == "answer":
        return {"generation": "edited_or_rejected_answer"}
    return {}


def fit_candidate(cause: Cause, observed_intents: set[str]) -> tuple[str, str, dict] | None:
    artifact, effect = _EFFECTS[cause]
    intents = [intent for intent in _EFFECT_INTENTS[effect] if intent in observed_intents]
    if not intents:
        return None
    payload = {"intents": intents}
    if effect == "query_expansion":
        payload["terms"] = list(_TERMS[intents[0] if len(intents) == 1 else "both"])
    return artifact, effect, payload
