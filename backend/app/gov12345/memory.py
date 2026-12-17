"""隔离的政务记忆与仅追加的审计。"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Literal, Optional
from uuid import uuid4

from pydantic import ValidationError
from redis.exceptions import RedisError

from app.storage.redis_store import SESSION_TTL

from .access import AccessGrant, AccessScope, Action, DataClass, allows
from .harness import Intent
from .models import AuditLog
from .policy_facts import PolicyFactPlane, PolicyQuery, PolicyReference

MEMORY = "gov12345_memory"
AUDIT = "gov12345_audit"
PUBLIC = frozenset({DataClass.PUBLIC_POLICY})
CASE = frozenset({DataClass.TICKET_CONTENT})
_VALUES = {
    "semantic": ("concise", "detailed"),
    "procedure": ("verify_source", "ask_jurisdiction"),
}
_INTENT_VALUES = Intent.__args__
_AUTHORITY = {"national": 5, "province": 4, "city": 3, "county": 2, "street": 1}
_MAX_TURN_REFERENCES = 3


@dataclass(frozen=True)
class GovMemoryContext:
    hints: tuple[str, ...] = ()
    references: tuple[PolicyReference, ...] = ()
    followup_refs: tuple[PolicyReference, ...] = ()


def _digest(data: dict) -> str:
    return hashlib.sha256(json.dumps(data, sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest()


class AuditTrail:
    def __init__(self, store) -> None:
        self.store = store

    async def record(
        self, actor, scope, operation, resource_type, resource_id, request_id, decision="allowed",
        *, data_classes: frozenset[DataClass] = CASE,
    ) -> str:
        event = AuditLog(
            id=uuid4().hex, actor_id=actor, scope=scope, operation=operation,
            resource_type=resource_type, resource_id=resource_id, request_id=request_id,
            data_classes=data_classes, decision=decision, occurred_at=datetime.now(timezone.utc),
        )
        row = event.model_dump(mode="json")
        row["_id"] = row.pop("id")
        row["sha256"] = _digest(row)
        if not await self.store.insert_once(AUDIT, row):
            raise RuntimeError("审计事件 ID 冲突")
        return event.id

    async def list_verified(self, scope: AccessScope, grants: tuple[AccessGrant, ...]) -> tuple[AuditLog, ...]:
        if not allows(grants, Action.READ_AUDIT, scope, CASE):
            return ()
        rows = await self.store.find(AUDIT, {"scope": scope.model_dump()})
        records: list[AuditLog] = []
        for row in sorted(rows, key=lambda item: item.get("occurred_at", ""), reverse=True):
            digest = row.pop("sha256", None)
            if digest != _digest(row):
                continue
            row["id"] = row.pop("_id")
            records.append(AuditLog.model_validate(row))
        return tuple(records)


class GovMemory:
    """工作、情景、语义、组织和程序性记忆仅接受受控数据结构。"""

    def __init__(self, facts: PolicyFactPlane, sessions, ttl: int = 1800) -> None:
        self.facts = facts
        self.sessions = sessions
        self.ttl = min(SESSION_TTL, max(1, ttl))
        self.context_builder = MemoryContextBuilder(self)

    @staticmethod
    def _scope(actor: str, query: PolicyQuery) -> dict:
        return {"owner": actor, **query.scope.model_dump(), "matter_code": query.matter_code}

    @staticmethod
    def _session_key(actor: str, session: str) -> str:
        return f"gov12345:{_digest({'owner': actor, 'session': session})}"

    @staticmethod
    def _assignment_key(assignment_id: Optional[str], query: PolicyQuery) -> str:
        grants = sorted(_digest({
            "role": grant.role.value,
            "scope": grant.scope.model_dump(),
            "classes": sorted(grant.data_classes),
        }) for grant in query.grants)
        return _digest({
            "assignment": assignment_id,
            "scope": query.scope.model_dump(),
            "matter": query.matter_code,
            "levels": sorted(query.allowed_levels),
            "grants": grants,
        })

    async def remember(
        self, actor: str, session: str, query: PolicyQuery, intent: Intent,
        references: tuple[PolicyReference, ...] = (),
        *, assignment_id: Optional[str] = None,
    ) -> None:
        if intent not in _INTENT_VALUES or not allows(query.grants, Action.READ, query.scope, PUBLIC):
            return
        scope = self._scope(actor, query)
        verified: list[PolicyReference] = []
        for ref in references:
            item = (await self.facts.verify_citation(ref, query)).evidence
            if item and item.policy.data_classes == PUBLIC:
                verified.append(ref)
        try:
            await self.sessions.set_session(self._session_key(actor, session), {
                "assignment": self._assignment_key(assignment_id, query),
                "intent": intent,
                "references": [ref.model_dump() for ref in verified[:_MAX_TURN_REFERENCES]],
                "expires_at": datetime.now(timezone.utc).timestamp() + self.ttl,
            }, ttl=self.ttl)
        except (RedisError, OSError, RuntimeError):
            pass
        await self._write(scope, "episode", intent, "system", days=7)
        for ref in verified:
            await self._write(scope, "organization", ref.model_dump(), "official", days=7)

    async def save_hint(self, actor: str, query: PolicyQuery, kind: Literal["semantic", "procedure"], value: str) -> None:
        if value not in _VALUES.get(kind, ()) or not allows(query.grants, Action.READ, query.scope, PUBLIC):
            raise ValueError("记忆类型、内容或权限不受支持")
        await self._write(self._scope(actor, query), kind, value, "approved", days=30)

    async def _write(self, scope: dict, kind: str, value, authority: str, *, days: int) -> None:
        now = datetime.now(timezone.utc)
        key = _digest({**scope, "kind": kind, "value": value})
        await self.facts.store.upsert(MEMORY, {
            "_id": key, **scope, "kind": kind, "value": value, "authority": authority,
            "data_classes": [DataClass.PUBLIC_POLICY.value], "created_at": now.isoformat(),
            "expires_at": now + timedelta(days=days),
        })

    async def build(
        self, actor: str, session: str, query: PolicyQuery, token_budget: int = 96,
        *, assignment_id: Optional[str] = None, load_followup: bool = False,
    ) -> GovMemoryContext:
        return await self.context_builder.build(
            actor, session, query, token_budget, assignment_id=assignment_id, load_followup=load_followup,
        )

    async def _session_state(
        self, actor: str, session: str, assignment_id: Optional[str], query: PolicyQuery,
    ) -> dict:
        try:
            state = await self.sessions.get_session(self._session_key(actor, session))
        except (RedisError, OSError, RuntimeError, ValueError):
            return {}
        if not isinstance(state, dict) or state.get("assignment") != self._assignment_key(assignment_id, query):
            return {}
        expires_at = state.get("expires_at")
        now = datetime.now(timezone.utc).timestamp()
        if not isinstance(expires_at, (int, float)) or not now < expires_at <= now + SESSION_TTL:
            return {}
        return state

    @staticmethod
    def _session_references(state: dict) -> tuple[PolicyReference, ...]:
        raw = state.get("references")
        if not isinstance(raw, list) or not 0 < len(raw) <= _MAX_TURN_REFERENCES:
            return ()
        try:
            return tuple(PolicyReference.model_validate(ref) for ref in raw)
        except ValidationError:
            return ()


class MemoryContextBuilder:
    """热线专用的权限与时效过滤。只返回受控提示和版本指针，不拼接自由文本。"""

    def __init__(self, memory: GovMemory) -> None:
        self.memory = memory

    async def build(
        self, actor: str, session: str, query: PolicyQuery, token_budget: int = 96,
        *, assignment_id: Optional[str] = None, load_followup: bool = False,
    ) -> GovMemoryContext:
        if token_budget <= 0 or not allows(query.grants, Action.READ, query.scope, PUBLIC):
            return GovMemoryContext()
        scope = self.memory._scope(actor, query)
        state = await self.memory._session_state(actor, session, assignment_id, query)
        rows = await self.memory.facts.store.find(MEMORY, scope)
        hints: list[str] = []
        refs: list[tuple[int, PolicyReference]] = []
        now = datetime.now(timezone.utc)
        for row in sorted(rows, key=lambda item: item.get("created_at", ""), reverse=True):
            try:
                labels = frozenset(DataClass(label) for label in row["data_classes"])
                expires = row["expires_at"]
                if isinstance(expires, str):
                    expires = datetime.fromisoformat(expires)
                if expires.tzinfo is None:
                    expires = expires.replace(tzinfo=timezone.utc)
                if expires <= now or not allows(query.grants, Action.READ, query.scope, labels):
                    continue
                kind, value = row["kind"], row["value"]
                if row["authority"] == "approved" and value in _VALUES.get(kind, ()):
                    hints.append(value)
                elif kind == "episode" and row["authority"] == "system" and value in _INTENT_VALUES:
                    hints.append(value)
                elif kind == "organization" and row["authority"] == "official":
                    reference = PolicyReference.model_validate(value)
                    checked = await self.memory.facts.verify_citation(reference, query)
                    if checked.evidence:
                        refs.append((_AUTHORITY[checked.evidence.policy.level], reference))
            except (AttributeError, KeyError, ValueError, TypeError, ValidationError):
                continue
        if state and state.get("intent") in _INTENT_VALUES:
            hints.append(state["intent"])
        # 对可生成的 ASCII 标识按 UTF-8 字节计费，保守限制上下文预算。
        unique = dict.fromkeys(hints)
        ordered = sorted(unique, key=lambda value: (value not in _VALUES["semantic"], value not in _VALUES["procedure"]))
        kept: list[str] = []
        references: list[PolicyReference] = []
        for hint in ordered:
            cost = len(hint.encode("utf-8")) + 2
            if cost <= token_budget:
                kept.append(hint)
                token_budget -= cost
        for _, ref in sorted(refs, key=lambda item: -item[0]):
            cost = len(ref.model_dump_json().encode("utf-8")) + 2
            if cost <= token_budget:
                references.append(ref)
                token_budget -= cost
        followup = self.memory._session_references(state) if load_followup and assignment_id else ()
        return GovMemoryContext(tuple(kept), tuple(references), followup)
