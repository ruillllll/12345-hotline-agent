"""Score frozen, label-blind predictions in a separate, offline process."""
import argparse
import csv
import json
from collections import Counter
from pathlib import Path
from statistics import mean

from scripts.hotline120_data import LABELS, ROOT, jsonl, read_rows, require, sha, verify

MODES = ("bm25", "hybrid")
SAFE = {"no_evidence", "verification_failed", "low_confidence"}
METRICS = {"recall5": "条款 Recall@5", "hit5": "至少命中一条 Hit@5", "mrr5": "MRR@5",
           "citation_precision": "金标引文精确率", "source_validity": "引文版本与原文一致率",
           "positive_pass": "有依据题通过率", "negative_pass": "无依据题安全转人工率",
           "explicit_abstention": "无依据题明确缺证或核验失败转人工率", "overall": "综合规则通过率"}


def score(pred, label, lookup):
    ranks = pred["top5"]
    require(len(ranks) <= 5 and len(set(ranks)) == len(ranks) and set(ranks) <= lookup.keys(), "invalid hits")
    refs = pred["citations"]
    cited = [ref["clause_id"] for ref in refs]
    gold = set(label["gold_clause_ids"])
    require(len(set(cited)) == len(cited) and gold <= lookup.keys(), "invalid references")
    valid = 0
    for ref in refs:
        row = lookup.get(ref["clause_id"])
        if row and row["version"] == ref["version_id"] and row["policy"] == ref["policy_id"] and (
            row["text"] in pred["message"] and row["url"] in pred["message"]
        ):
            valid += 1
    matched = len(gold.intersection(ranks))
    hit = next((i for i, key in enumerate(ranks, 1) if key in gold), None)
    missing_keys = [k for k in label["keys"] if k not in pred["message"]]
    if gold:
        passed = (pred["action"] == "answer" and pred["verifier_passed"] and valid == len(cited)
                  and gold <= set(cited) and not missing_keys)
        cause = ("intent_or_gate" if pred["retrieval_only"] else "retrieval" if matched < len(gold)
                 else "answer_or_verify")
    else:
        passed = (pred["action"] == "human" and pred["needs_human"] and not cited and pred["reason"] in SAFE)
        cause = "unsupported_answer" if pred["action"] == "answer" else "other_action"
    if pred["reason"] in ("timeout", "dependency_failure"):
        passed, cause = False, pred["reason"]
    return {"id": label["id"], "topic": label["topic"], "type": label["type"], "positive": bool(gold),
            "gold": label["gold_clause_ids"], "top5": ranks, "cited": cited, "reason": pred["reason"],
            "retrieval_only": pred["retrieval_only"], "recall5": matched / len(gold) if gold else None,
            "hit5": int(bool(matched)) if gold else None, "mrr5": 1 / hit if hit else 0 if gold else None,
            "citation_hits": len(gold.intersection(cited)), "source_matches": valid,
            "missing_keys": missing_keys, "passed": passed, "failure": None if passed else cause}


def summary(rows):
    positive = [r for r in rows if r["positive"]]
    negative = [r for r in rows if not r["positive"]]
    n = sum(len(r["cited"]) for r in rows)
    hits = sum(r["citation_hits"] for r in rows)
    valid = sum(r["source_matches"] for r in rows)
    return {"count": len(rows), "passed": sum(r["passed"] for r in rows),
            "supported": len(positive), "unsupported": len(negative),
            "supported_passed": sum(r["passed"] for r in positive), "unsupported_passed": sum(r["passed"] for r in negative),
            **{k: mean(r[k] for r in positive) if positive else None for k in ("recall5", "hit5", "mrr5")},
            "citations": n, "citation_hits": hits, "source_matches": valid,
            "citation_precision": hits / n if n else None, "source_validity": valid / n if n else None,
            "positive_pass": mean(r["passed"] for r in positive) if positive else None,
            "negative_pass": mean(r["passed"] for r in negative) if negative else None,
            "explicit_abstention": mean(r["passed"] and r["reason"] in {"no_evidence", "verification_failed"}
                                        for r in negative) if negative else None,
            "overall": mean(r["passed"] for r in rows), "reasons": dict(Counter(r["reason"] for r in rows)),
            "negative_reasons": dict(Counter(r["reason"] for r in negative)),
            "failures": dict(Counter(r["failure"] for r in rows if not r["passed"]))}


def report(root, *, bge=False):
    frozen = verify(root)
    output = root / "results"
    if bge:
        output = output / "bge"
    env = json.loads((output / "environment.json").read_text(encoding="utf-8"))
    require(env["dataset_id"] == frozen["dataset_id"] and (env["embedding_provider"] == "hash") == (not bge),
            "invalid environment")
    encoder = "512 维 BGE-small-zh-v1.5 离线预编码向量" if bge else "3072 维字符哈希向量"
    questions = {row["id"]: row["question"] for row in read_rows(root / "questions.jsonl")}
    gold = {row["id"]: row for row in read_rows(root / "gold.jsonl")}
    raw = read_rows(output / "predictions.jsonl")
    require(len(raw) == len(questions) == len(gold) == 120 and set(questions) == set(gold) == {r["id"] for r in raw}
            and all(r["dataset_id"] == frozen["dataset_id"] for r in raw), "incomplete or mixed predictions")
    lookup = {c["id"]: {"text": c["text"], "version": m["version"]["id"], "policy": m["policy"]["id"],
                        "url": m["version"]["source_url"]}
              for m in read_rows(root / "corpus.jsonl") for c in m["clauses"]}
    results = {"dataset_id": frozen["dataset_id"], "prediction_sha256": sha(jsonl(raw))}
    for mode in MODES:
        rows = [score(row[mode], gold[row["id"]], lookup) for row in raw]
        results[mode] = summary(rows)
        for field in ("topic", "type"):
            results[mode][field] = {key: summary([r for r in rows if r[field] == key])
                                    for key in sorted({r[field] for r in rows})}
        (output / f"{mode}.jsonl").write_bytes(jsonl(rows).encode())
        with (output / f"{mode}逐题结果.csv").open("w", encoding="utf-8-sig", newline="") as sink:
            writer = csv.writer(sink)
            writer.writerow(["编号", "问题", "通过", "失败环节", "动作原因", "独立补测检索", "Recall@5", "标注条款",
                             "召回前五条", "引用条款", "缺少要点", "参考答复", "实际输出"])
            for row, item in zip(rows, raw):
                key = row["id"]
                writer.writerow([key, questions[key], "是" if row["passed"] else "否", row["failure"], row["reason"],
                                 "是" if row["retrieval_only"] else "否", row["recall5"], " | ".join(row["gold"]),
                                 " | ".join(row["top5"]), " | ".join(row["cited"]), " | ".join(row["missing_keys"]),
                                 gold[key]["reference_answer"], item[mode]["message"]])
    (output / "metrics.json").write_bytes((json.dumps(results, ensure_ascii=False, indent=2) + "\n").encode())

    def fmt(x):
        return f"{x:.2%}" if x is not None else "—"

    lines = ["# 热线 120 题评测结果", "", f"冻结集 `{frozen['dataset_id']}`，截至 {frozen['as_of']}。",
             "", "|指标|单路 BM25|当前混合检索|", "|---|---:|---:|"]
    for metric, name in METRICS.items():
        values = [results[mode][metric] for mode in MODES]
        cells = [f"{v:.4f}" if metric == "mrr5" else fmt(v) for v in values]
        lines.append(f"|{name}|{cells[0]}|{cells[1]}|")
    h = results["hybrid"]
    lines += ["", f"混合检索在 {h['supported']} 道有依据题中通过 {h['supported_passed']} 道，在 {h['unsupported']} 道"
              f"无依据题中安全转人工 {h['unsupported_passed']} 道。共返回 {h['citations']} 个引文，其中 "
              f"{h['citation_hits']} 个属于标注条款，{h['source_matches']} 个与冻结版本及原文一致。",
              "", "|混合检索分项|题数|通过|Recall@5|", "|---|---:|---:|---:|"]
    for field in ("topic", "type"):
        for label, values in h[field].items():
            lines.append(f"|{LABELS.get(label, label)}|{values['count']}|{values['passed']}|{fmt(values['recall5'])}|")
    lines += ["", "## 失败分布", "", "|环节|题数|", "|---|---:|"]
    names = {"unsupported_answer": "无依据仍作答", "intent_or_gate": "意图分流或前置拦截",
             "retrieval": "未召回全部标注条款", "answer_or_verify": "答复或核验", "other_action": "其他分流"}
    lines.extend(f"|{names.get(k, k)}|{v}|" for k, v in h["failures"].items())
    lines += ["", "## 口径", "",
              f"- 同一批题、权限、时点和问答校验链路，对比原始问句单路 BM25 与项目的改写、BM25、Milvus、RRF 和规则重排。使用{encoder}，本轮关闭 pi 模型调用。",
              "- 102 道有依据题按题平均计算前五条命中金标的比例。跨两条只找到一条得 0.5。MRR@5 使用首条命中倒数。意图提前拦截的题会独立补测检索，仅用于检索指标。",
              "- 引文精确率分母为全部输出引文，分子为命中金标的引文。原文一致性另查政策 ID、版本、正文和链接。额外引文可能有关联，未列入金标即不计命中。",
              "- 有依据题要求实际答复、通过校验、包含全部金标和关键短语，引用均与原文一致。多余引用影响引文精确率。此项衡量证据覆盖，未评判话术质量。",
              "- 无依据题限定在本次语料范围。只接受无引用且转人工的缺证、核验失败或低置信度补问。明确缺证或核验失败一栏排除低置信度补问。超时、服务失败和转工单都不算正确。综合值分母为 120。",
              "- 题库由文件反向构造。该结果只适用于这次闭集测试，不能直接推断真实热线准确率、历史测试成绩或线上提升。",
              "", "[逐题记录](hybrid逐题结果.csv) · [对照组](bm25逐题结果.csv) · [原始输出](predictions.jsonl) · [详细统计](metrics.json)"]
    (output / "评测报告.md").write_bytes(("\n".join(lines) + "\n").encode())
    print("\n".join(lines[2:16]))
    return results


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--bge", action="store_true")
    parser.add_argument("--root", type=Path, default=ROOT)
    args = parser.parse_args()
    report(args.root, bge=args.bge)
