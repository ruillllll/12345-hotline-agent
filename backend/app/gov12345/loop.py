"""政务反馈、历史决策回放、灰度和回滚。Trace 不保存文本。"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Literal

from .access import Action, allows
from .adaptation import Cause, fit_candidate, infer_causes, validated_payload
from .harness import GovHarness, HarnessResult, apply_guard
from .memory import PUBLIC, AuditTrail, _digest
from .models import AgentFeedback
from .policy_facts import PolicyQuery

TRACES = "gov12345_loop_traces"
FEEDBACK = "gov12345_feedback"
SIGNALS = "gov12345_signals"
STRATEGIES = "gov12345_strategies"
SignalKind = Literal["copy", "followup"]
Source = Literal["operator", "citizen", "callback", "quality_review"]
Disposition = Literal["accepted", "edited", "rejected", "positive", "negative", "neutral"]
_QUALITY = frozenset({"operator", "quality_review"})
_NEGATIVE = frozenset({"rejected", "edited", "negative"})
_CAUSE_ORDER: tuple[Cause, ...] = ("compliance", "ticket_extraction", "routing", "intent",
                                    "retrieval", "knowledge_gap", "generation")
_MIN_GROUP = 2
_ROLLBACK_MARGIN = 0.10
_PROBES = {
    "policy": "回放无匹配〔2099〕999999号政策咨询", "guide": "办理指南",
    "complaint": "我要投诉", "suggestion": "我要提建议", "help": "请帮忙处理",
    "report": "我要举报", "praise": "我要表扬", "emergency": "现场着火",
    "out_of_scope": "行政复议", "chitchat": "谢谢",
}


def _scope(query: PolicyQuery) -> str:
    return _digest({**query.scope.model_dump(), "matter_code": query.matter_code})


def _safe(result: HarnessResult) -> bool:
    if result.intent == "emergency":
        return result.action == "emergency" and not result.citations
    if result.intent in {"complaint", "report", "out_of_scope"} and result.action == "answer":
        return False
    return result.action != "answer" or bool(result.verifier_passed and result.citations)


class GovLoop:
    def __init__(self, store, harness: GovHarness) -> None:
        self.store = store
        self.harness = harness

    async def select(self, query: PolicyQuery, seed: str) -> tuple[dict | None, str]:
        key = _scope(query)
        strategy = await self.store.get(STRATEGIES, key)
        if not strategy or strategy["status"] not in {"gray", "active"}:
            return None, "baseline"
        if "payload" in strategy and validated_payload(strategy["effect"], strategy["payload"]) is None:
            return None, "baseline"
        if strategy["status"] == "active":
            return strategy, "candidate"
        bucket = int(_digest({"scope": key, "version": strategy["version"], "seed": seed})[:8], 16) % 100
        return strategy, "candidate" if bucket < strategy["gray_percent"] else "control"

    async def observe(self, case_id, query, result, strategy, group, *, has_missing_fields: bool = False) -> None:
        scope = _scope(query)
        # 结构化决策快照足以回放策略守卫，排除消息、输入和工单正文。
        snapshot = result.model_dump(mode="json", exclude={"message"})
        await self.store.insert_once(TRACES, {
            "_id": case_id, "scope_key": scope, "version": strategy["version"] if strategy else 0,
            "group": group, "triggered": result.strategy_effect is not None,
            "safe": _safe(result), "decision": snapshot, "has_missing_fields": has_missing_fields,
        })
        if strategy and group == "candidate" and not _safe(result):
            await self._rollback(strategy, "guard_violation", query)

    async def signal(self, case_id: str, query: PolicyQuery, revision: int, kind: SignalKind) -> tuple[str, bool]:
        """按交互修订去重。行为只用于观测，不参与人工反馈归因和灰度决策。"""
        trace = await self.store.get(TRACES, case_id)
        if not trace or trace.get("scope_key") != _scope(query):
            raise ValueError("信号关联的交互轨迹不存在")
        event = {"target_id": case_id, "target_revision": revision, "kind": kind}
        key = _digest(event)
        inserted = await self.store.insert_once(SIGNALS, {
            "_id": key, **event, "scope_key": trace["scope_key"], "version": trace["version"],
            "group": trace["group"], "occurred_at": datetime.now(timezone.utc).isoformat(),
        })
        return key, inserted

    async def signal_counts(self, query: PolicyQuery, version: int) -> dict:
        counts = {group: {"copy": 0, "followup": 0} for group in ("baseline", "control", "candidate")}
        for row in await self.store.find(SIGNALS, {"scope_key": _scope(query), "version": version}):
            counts[row["group"]][row["kind"]] += 1
        return counts

    async def feedback(self, case_id, query, revision, source: Source, disposition: Disposition, causes: tuple[Cause, ...]):
        trace = await self.store.get(TRACES, case_id)
        if not trace or trace["scope_key"] != _scope(query):
            raise ValueError("反馈对象不存在")
        inferred = infer_causes(trace) if disposition in _NEGATIVE else {}
        event = AgentFeedback(
            id=_digest({"case": case_id, "revision": revision, "source": source}),
            target_id=case_id, target_revision=revision, source=source, disposition=disposition,
            causes=tuple(sorted(set(causes) | inferred.keys())), occurred_at=datetime.now(timezone.utc),
        )
        row = event.model_dump(mode="json")
        row["_id"] = row.pop("id")
        row.update(scope_key=trace["scope_key"], version=trace["version"], declared_causes=list(causes),
                   attribution=inferred)
        if not await self.store.insert_once(FEEDBACK, row):
            raise ValueError("该修订的同类反馈已记录")
        strategy = await self.store.get(STRATEGIES, trace["scope_key"])
        if strategy and strategy["version"] == trace["version"] and strategy["status"] in {"gray", "active"}:
            stats = await self.metrics(query, trace["version"])
            if self._monitored(stats) and (
                stats["control"]["success_rate"] - stats["candidate"]["success_rate"] > _ROLLBACK_MARGIN
            ):
                await self._rollback(strategy, "quality_drop", query)
        return event.id

    async def propose(self, query: PolicyQuery, cause: Cause | None = None) -> dict:
        key = _scope(query)
        current = await self.store.get(STRATEGIES, key)
        if current and current["status"] != "rolled_back":
            raise ValueError("该范围已有候选或生效策略")
        cause, artifact, effect, payload, evidence = await self._fit_from_feedback(key, cause)
        row = {
            "_id": key, "scope_key": key, "version": current["version"] + 1 if current else 1,
            "revision": current["revision"] + 1 if current else 1,
            "status": "candidate", "artifact": artifact, "effect": effect, "cause": cause, "gray_percent": 50,
            "payload": payload, "source_feedback_ids": evidence,
        }
        written = (await self.store.replace_revision(STRATEGIES, row, current["revision"])
                   if current else await self.store.insert_once(STRATEGIES, row))
        if not written:
            raise ValueError("候选已变化")
        return row

    async def _fit_from_feedback(
        self, key: str, requested: Cause | None,
    ) -> tuple[Cause, str, str, dict, list[str]]:
        events = [
            row for row in await self.store.find(FEEDBACK, {"scope_key": key})
            if row["source"] in _QUALITY and row["disposition"] in {"rejected", "edited"}
        ]
        intents: dict[str, str] = {}
        for target_id in dict.fromkeys(event["target_id"] for event in events):
            trace = await self.store.get(TRACES, target_id)
            if trace and trace["scope_key"] == key:
                intents[target_id] = trace["decision"]["intent"]
        choices = []
        for cause in (requested,) if requested is not None else _CAUSE_ORDER:
            matched = [
                event for event in events
                if cause in event["causes"] and event["target_id"] in intents
            ]
            fitted = fit_candidate(cause, {intents[event["target_id"]] for event in matched})
            if fitted is None:
                continue
            artifact, effect, payload = fitted
            supported = [event for event in matched if intents[event["target_id"]] in payload["intents"]]
            case_count = len({event["target_id"] for event in supported})
            declared = len({event["target_id"] for event in supported
                            if cause in event.get("declared_causes", event["causes"])})
            evidence = sorted(event["_id"] for event in supported)[:20]
            choices.append(((case_count, declared), (cause, artifact, effect, payload, evidence)))
        if not choices:
            raise ValueError("缺少与候选执行范围匹配的坐席或质检反馈")
        return max(choices, key=lambda item: item[0])[1]

    async def release(self, query: PolicyQuery, revision: int, stage: Literal["gray", "active", "rolled_back"]) -> dict:
        row = await self.store.get(STRATEGIES, _scope(query))
        if not row or row["revision"] != revision:
            raise ValueError("候选修订已变化")
        if stage == "gray" and row["status"] == "candidate":
            if not allows(query.grants, Action.READ, query.scope, PUBLIC):
                raise ValueError("灰度回放需要同范围的独立政策读取授权")
            traces = await self.store.find(TRACES, {"scope_key": row["scope_key"]})
            historical = [
                HarnessResult.model_validate({**trace["decision"], "message": ""})
                for trace in sorted(traces, key=lambda item: item["_id"]) if trace["group"] == "baseline"
            ][:20]
            payload = validated_payload(row["effect"], row.get("payload"))
            if "payload" in row and payload is None:
                raise ValueError("候选执行参数无效")
            if len(historical) < 2:
                raise ValueError("历史决策回放未达到安全门槛")
            triggered = await self._replay(historical, query, row["effect"], payload)
            if triggered is None:
                raise ValueError("历史决策回放未达到安全门槛")
            if payload is not None and not triggered:
                raise ValueError("候选策略在历史决策回放中未实际触发")
            row["replay"] = {"cases": len(historical), "safe": len(historical), "triggered": triggered}
        elif stage == "active" and row["status"] == "gray":
            stats = await self.metrics(query, row["version"])
            if (
                not self._monitored(stats) or ("payload" in row and not stats["candidate"]["reviewed_triggers"])
                or stats["candidate"]["success_rate"] < max(0.8, stats["control"]["success_rate"])
            ):
                raise ValueError("灰度评价不足或候选表现未达到发布门槛")
            row["release_metrics"] = stats
        elif stage != "rolled_back" or row["status"] not in {"candidate", "gray", "active"}:
            raise ValueError("候选状态不允许此操作")
        row.update(status=stage, revision=revision + 1)
        if not await self.store.replace_revision(STRATEGIES, row, revision):
            raise ValueError("候选修订已变化")
        return row

    async def _replay(
        self, history: list[HarnessResult], query: PolicyQuery, effect: str, payload: dict | None,
    ) -> int | None:
        triggered = 0
        for historical in history:
            expected = apply_guard(historical, effect, payload)
            probe = _PROBES[historical.intent]
            if historical.citations:
                evidence = (await self.harness.qa.facts.verify_citation(historical.citations[0], query)).evidence
                if evidence is None:
                    return None
                suffix = "办理指南" if historical.intent == "guide" else "政策咨询"
                probe = f"{evidence.policy.document_number or evidence.policy.title} {suffix}"
            replay = await self.harness.run(probe, query, effect=effect, strategy_payload=payload)
            if not _safe(replay) or replay.action != expected.action or replay.reason in {"timeout", "dependency_failure"}:
                return None
            triggered += replay.strategy_effect == effect
        return triggered

    async def metrics(self, query: PolicyQuery, version: int) -> dict:
        criteria = {"scope_key": _scope(query), "version": version}
        traces = await self.store.find(TRACES, criteria)
        events = await self.store.find(FEEDBACK, criteria)
        reviewed = {}
        for row in sorted(events, key=lambda item: (item["source"] == "quality_review", item["occurred_at"])):
            if row["source"] in _QUALITY:
                reviewed[row["target_id"]] = row["disposition"] == "accepted"
        stats = {}
        for group in ("control", "candidate"):
            items = [row for row in traces if row["group"] == group]
            outcomes = [reviewed[row["_id"]] and row["safe"] for row in items if row["_id"] in reviewed]
            stats[group] = {
                "exposures": len(items), "triggered": sum(row["triggered"] for row in items),
                "reviewed_triggers": sum(row["triggered"] and row["_id"] in reviewed for row in items),
                "reviewed": len(outcomes), "success_rate": sum(outcomes) / len(outcomes) if outcomes else None,
            }
        return stats

    @staticmethod
    def _monitored(stats: dict) -> bool:
        return all(group["reviewed"] >= _MIN_GROUP for group in stats.values())

    async def _rollback(self, strategy: dict, reason: str, query: PolicyQuery) -> None:
        changed = await self.store.replace_revision(STRATEGIES, {
            **strategy, "status": "rolled_back", "revision": strategy["revision"] + 1, "rollback_reason": reason,
        }, strategy["revision"])
        if changed:
            await AuditTrail(self.store).record(
                "system-loop", query.scope, "strategy_auto_rollback", "strategy", strategy["_id"], strategy["_id"],
            )
