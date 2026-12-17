"""Score model-assisted runs against the unchanged 120-question set and BGE controls.

From backend: python -m scripts.hotline120_llm_report
"""
import argparse
import csv
import json
import math
from collections import Counter
from html import escape
from pathlib import Path

from scripts.hotline120_data import LABELS, ROOT, jsonl, read_rows, require, sha, verify
from scripts.hotline120_score import METRICS, score, summary
from scripts.hotline120_view import FAILURES, SCRIPT, STYLE, badge, percent, refs

GROUPS = {"bm25": "单路 BM25", "bge": "BGE 混合检索", "llm": "大模型组"}
FAIL = {**FAILURES, "model_failure": "模型调用失败", "model_fallback": "模型降级", "no_model_call": "未调用模型"}
FILTERS = {"": "全部", "failed": "大模型未通过", "misquote": "含非金标引用", "unsupported": "无依据",
           "unsafe": "无依据未通过", "miss": "有依据未作答", "multi": "跨条款", "degraded": "调用异常",
           "gain": "本轮新增通过", "loss": "本轮退步"}
CARDS = {"citation_precision": "金标引文精确率", "explicit_abstention": "明确缺证或核验失败转人工率",
         "negative_pass": "无依据题安全转人工率", "positive_pass": "有依据题通过率",
         "recall5": "条款 Recall@5", "source_validity": "引文原文一致率"}


def model_issue(pred, trace):
    """Only the final attempt of a stage determines whether that stage failed."""
    calls = trace["calls"]
    require(isinstance(calls, list), "invalid model call list")
    final = {}
    for call in calls:
        require(isinstance(call.get("stage"), str) and call["stage"].strip()
                and type(call.get("ok")) is bool, "invalid model call")
        final[call["stage"]] = call
    if pred["reason"] in {"timeout", "dependency_failure"}:
        return pred["reason"]
    if not final:
        return "no_model_call"
    if any(not c["ok"] for c in final.values()):
        return "model_failure"
    if any(r.get("fallback") or r.get("degraded") or r.get("status") == "fallback"
           for r in (pred, trace, *final.values())):
        return "model_fallback"
    return None


def score_model(pred, trace, label, lookup):
    row = score(pred, label, lookup)
    issue = model_issue(pred, trace)
    if issue:
        row.update(passed=False, failure=issue)
    elif not row["passed"] and row["positive"] and not pred["retrieval_only"]:
        # Recall@5 measures ranking. Diagnose the failure against the evidence pool actually supplied.
        candidates = set(pred.get("candidate_ids", pred["top5"]))
        if set(label["gold_clause_ids"]) <= candidates:
            row["failure"] = "answer_or_verify"
    row["model_issue"] = issue
    return row


def read_run(folder, frozen, ids):
    env = json.loads((folder / "environment.json").read_text(encoding="utf-8"))
    rows = read_rows(folder / "predictions.jsonl")
    by_id = {p["id"]: p for p in rows}
    require(len(rows) == len(ids) == 120 and by_id.keys() == ids, "missing or duplicate predictions")
    require(env.get("dataset_id", frozen) == frozen and all(p["dataset_id"] == frozen for p in rows),
            "mixed or stale dataset")
    return env, by_id, sha(jsonl(rows))


def evaluate(root, output):
    frozen = verify(root)
    qs = {q["id"]: q["question"] for q in read_rows(root / "questions.jsonl")}
    labels = {g["id"]: g for g in read_rows(root / "gold.jsonl")}
    require(len(labels) == 120 and labels.keys() == qs.keys(), "incomplete labels")
    lookup = {c["id"]: {"policy": m["policy"]["id"], "version": m["version"]["id"], "text": c["text"],
                        "name": m["policy"]["title"] + " · " + c["locator"], "url": m["version"]["source_url"]}
              for m in read_rows(root / "corpus.jsonl") for c in m["clauses"]}
    dataset = frozen["dataset_id"]
    baseline = root / "results" / "bge"
    _, controls, base_digest = read_run(baseline, dataset, qs.keys())
    previous = json.loads((baseline / "metrics.json").read_text(encoding="utf-8"))
    require(base_digest == previous["prediction_sha256"] and previous["dataset_id"] == dataset,
            "baseline predictions changed")
    env, run, digest = read_run(output, dataset, qs.keys())
    model = env["model"]
    require(isinstance(model, str) and model.strip() and len(model.splitlines()) == 1, "invalid model name")
    metrics = {"model": model, "dataset_id": dataset, "prediction_sha256": digest,
               "baseline_prediction_sha256": base_digest}
    cases, attempts = [], []
    for key, question in qs.items():
        old, new, label = controls[key], run[key], labels[key]
        pred = {"bm25": old["bm25"], "bge": old["hybrid"], "llm": new["hybrid"]}
        rows = {k: score(pred[k], label, lookup) for k in ("bm25", "bge")}
        rows["llm"] = score_model(pred["llm"], new["llm"], label, lookup)
        calls = new["llm"]["calls"]
        attempts.extend(calls)
        cases.append({"label": label, "question": question, "pred": pred, "rows": rows, "calls": calls})
    for group in GROUPS:
        rows = [c["rows"][group] for c in cases]
        stats = summary(rows)
        stats["explicit_count"] = sum(not r["positive"] and r["passed"] and r["reason"] != "low_confidence"
                                      for r in rows)
        stats["positive_abstentions"] = sum(c["rows"][group]["positive"] and c["pred"][group]["action"] != "answer"
                                            for c in cases)
        stats["questions_with_extra_citations"] = sum(r["citation_hits"] < len(r["cited"]) for r in rows)
        for field in ("topic", "type"):
            stats[field] = {x: summary([r for r in rows if r[field] == x]) for x in sorted({r[field] for r in rows})}
        metrics[group] = stats
    counts = Counter(t["stage"] for t in attempts)
    success = Counter(t["stage"] for t in attempts if t["ok"])
    require(sum(success.values()) > 0, "no successful model calls")
    usages = [t["usage"] for t in attempts if t.get("usage")]
    metrics["calls"] = {
        "reported_models": dict(Counter(t["model"] for t in attempts if t.get("model"))),
        "usage_count": len(usages), "reported_tokens": sum(t["totalTokens"] for t in usages),
        "total": len(attempts), "successful": sum(success.values()),
        "questions_called": sum(bool(c["calls"]) for c in cases),
        "questions_with_success": sum(any(a["ok"] for a in c["calls"]) for c in cases),
        "degraded_questions": sum(bool(c["rows"]["llm"]["model_issue"]) for c in cases),
        "by_stage": {k: {"total": n, "successful": success[k]} for k, n in sorted(counts.items())},
    }
    metrics["changes"] = {
        "gained": [c["label"]["id"] for c in cases if not c["rows"]["bge"]["passed"] and c["rows"]["llm"]["passed"]],
        "lost": [c["label"]["id"] for c in cases if c["rows"]["bge"]["passed"] and not c["rows"]["llm"]["passed"]],
    }
    return metrics, cases, lookup


def call_text(calls):
    notes = []
    for call in calls:
        ms = call.get("latency_ms")
        duration = f" {ms:.0f} ms" if isinstance(ms, (int, float)) and math.isfinite(ms) and ms >= 0 else ""
        status = "成功" if call["ok"] else "失败"
        notes.append(f"{call['stage']} {status}{duration}")
    return " · ".join(notes) or "未调用模型"


def csv_text(value):
    if isinstance(value, str) and value.lstrip().startswith(("=", "+", "-", "@")):
        return "'" + value
    return value


def write_csv(path, cases):
    with path.open("w", encoding="utf-8-sig", newline="") as sink:
        writer = csv.writer(sink)
        writer.writerow(["编号", "问题", "领域", "题型", "BM25 通过", "BGE 通过", "大模型通过", "失败环节",
                         "模型调用", "动作", "原因", "参考答复", "实际答复", "标注条款", "实际引用", "金标命中数",
                         "原文一致数", "引用总数", "缺少要点", "Recall@5", "召回前五条", "独立补测检索", "官方来源"])
        for case in cases:
            label, scores, pred = case["label"], case["rows"], case["pred"]["llm"]
            r = scores["llm"]
            writer.writerow(map(csv_text, [
                label["id"], case["question"], label["topic"], LABELS[label["type"]],
                *("是" if scores[g]["passed"] else "否" for g in GROUPS), FAIL.get(r["failure"], ""),
                call_text(case["calls"]), pred["action"], r["reason"], label["reference_answer"], pred["message"],
                " | ".join(r["gold"]), " | ".join(r["cited"]), r["citation_hits"], r["source_matches"],
                len(r["cited"]), " | ".join(r["missing_keys"]), r["recall5"], " | ".join(r["top5"]),
                "是" if r["retrieval_only"] else "否", label["source_url"],
            ]))


NOTES = [
    "金标引文精确率按命中标注条款的引文数除以全部输出引文数。引文原文一致率另核对政策、版本、正文和网址。未穷尽标注的相关引文也会降低前一指标。",
    "条款 Recall@5 在 102 道有依据题上按题取平均，需两条而找到一条得 0.5。独立补测的检索只算检索分，不给实际答复加分。",
    "有依据题须实际答复、通过核验、原文一致，并覆盖全部标注条款和关键短语。多余引文另计入引文精确率。",
    "18 道无依据题要求无引文转人工。安全转人工含低置信度补问，明确缺证或核验失败单列。综合通过率按全部 120 题计算。",
    "模型组未调用、超时、依赖失败、降级或阶段最终失败均记为未通过。同阶段重试以最后一次为准，提前结束不要求补齐后续步骤。",
    "本轮由 pi 调用真实模型，负责分流、改写、证据选择和复核。检索先取最多 16 个候选，Recall@5 仍只看原始排序前五条。最终答复由后端按模型选中的条款 ID 回填原文。",
    "同题对照反映整套流程的变化。题目由政策反向构造，结果限于本轮闭集规则评测，未做独立人工盲审。",
]


def markdown(metrics):
    m, calls, changes = metrics["llm"], metrics["calls"], metrics["changes"]
    model = escape(metrics["model"]).replace("`", "")
    target_hits = math.ceil(m["citations"] * 961 / 1000)
    precision_note = (f"以当前引文总数计算，精确率达 96.1% 需要命中至少 {target_hits} 条。"
                      if m["citations"] else "未返回引文，精确率不可计算。")
    lines = ["# 12345 热线政策问答 · 真实模型对照", "",
             f"模型 **{model}** 在同一套 120 题中通过 {m['passed']} 题。与上一轮 BGE 相比，"
             f"新增通过 {len(changes['gained'])} 题，退步 {len(changes['lost'])} 题。",
             "", "|指标|单路 BM25|BGE 混合检索|大模型组|", "|---|---:|---:|---:|"]
    for key, name in METRICS.items():
        values = [metrics[g][key] for g in GROUPS]
        cells = [f"{v:.4f}" if key == "mrr5" else percent(v) for v in values]
        lines.append(f"|{name}|" + "|".join(cells) + "|")
    lines += ["", "## 引用和拒答", "",
              f"- 全部 {m['citations']} 条引文中，{m['citation_hits']} 条命中金标，{m['source_matches']} 条与原文一致。"
              f"{m['questions_with_extra_citations']} 道题引用了金标以外的条款。{precision_note}",
              f"- 无依据题安全转人工 {m['unsupported_passed']}/18，明确缺证或核验失败 {m['explicit_count']}/18。"
              "只有全部 18 题通过才达到 97.3% 的目标，17 题通过为 94.44%。",
              f"- 有依据题通过 {m['supported_passed']}/102，另有 {m['positive_abstentions']} 道未直接作答。",
              "", "## 模型调用", "",
              f"{calls['questions_called']} 题发起调用，{calls['questions_with_success']} 题至少成功一次。"
              f"按尝试统计，{calls['total']} 次调用中成功 {calls['successful']} 次。"
              f"共 {calls['degraded_questions']} 题未调用、降级或最终失败。",
              f"接口返回用量的调用共 {calls['usage_count']} 次，合计 {calls['reported_tokens']:,} tokens。",
              f"无依据题中有 {m['negative_reasons'].get('no_evidence', 0)} 道被判定为缺少可用依据，"
              f"{m['negative_reasons'].get('verification_failed', 0)} 道未通过核验。",
              "", "|阶段|尝试|成功|", "|---|---:|---:|"]
    lines.extend(f"|{escape(stage)}|{s['total']}|{s['successful']}|" for stage, s in calls["by_stage"].items())
    lines += ["", "## 大模型组分项", "", "|领域或题型|通过题数|条款 Recall@5|", "|---|---:|---:|"]
    for field in ("topic", "type"):
        lines.extend(f"|{LABELS.get(k, k)}|{v['passed']}/{v['count']}|{percent(v['recall5'])}|"
                     for k, v in m[field].items())
    if m["failures"]:
        lines += ["", "## 未通过原因", ""]
        lines.extend(f"- {FAIL.get(k, k)} {v} 题" for k, v in m["failures"].items())
    lines += ["", "## 评分口径", "", *["- " + note for note in NOTES], "",
              "冻结集 " + metrics["dataset_id"], "", "预测 SHA-256 " + metrics["prediction_sha256"], "",
              "[交互看板](评测看板.html) · [逐题结果](逐题结果.csv) · [原始预测](predictions.jsonl) · [详细统计](metrics.json)"]
    return "\n".join(lines) + "\n"


def card(key, label, metrics):
    rows = []
    for g in reversed(GROUPS):
        m = metrics[g]
        value = m[key]
        counts = {"citation_precision": (m["citation_hits"], m["citations"]),
                  "source_validity": (m["source_matches"], m["citations"]),
                  "explicit_abstention": (m["explicit_count"], m["unsupported"]),
                  "negative_pass": (m["unsupported_passed"], m["unsupported"]),
                  "positive_pass": (m["supported_passed"], m["supported"])}
        detail = "%d/%d" % counts[key] if key in counts else "102 题均值"
        rows.append(f'<div class="meter {"hybrid" if g == "llm" else ""}"><div>{GROUPS[g]}'
                    f'<small>{detail}</small><b>{percent(value)}</b></div>'
                    f'<i><span style="width:{100 * (value or 0):.3f}%"></span></i></div>')
    return f'<article><h3>{label}</h3>{"".join(rows)}</article>'


def case_html(n, case, lookup):
    label, rows, preds = case["label"], case["rows"], case["pred"]
    model, old = rows["llm"], rows["bge"]
    topic, kind = escape(label["topic"]), label["type"]
    flags = {
        "failed": not model["passed"], "misquote": model["citation_hits"] < len(model["cited"]),
        "unsupported": not model["positive"], "unsafe": not model["positive"] and not model["passed"],
        "multi": kind == "multi", "miss": model["positive"] and preds["llm"]["action"] != "answer",
        "degraded": model["model_issue"], "gain": not old["passed"] and model["passed"],
        "loss": old["passed"] and not model["passed"],
    }
    active = " ".join(key for key, val in flags.items() if val)
    gold = refs(model["gold"], lookup, []) if model["gold"] else "无标注条款，预期安全转人工"
    panels = []
    for group in reversed(GROUPS):
        r = rows[group]
        title = "独立补测检索，未用于答复" if r["retrieval_only"] else "检索前五条"
        extra = ""
        candidates = preds[group].get("candidate_ids", [])
        if len(candidates) > 5:
            extra = (f'<details class="rank"><summary>全部 {len(candidates)} 条检索候选</summary>'
                     f'{refs(candidates, lookup, model["gold"])}</details>')
        missing = "、".join(r["missing_keys"])
        issues = f'<span class="error">{FAIL.get(r["failure"], "")}</span>'
        if missing:
            issues += f'<p class="error">缺少要点　{escape(missing)}</p>'
        panels.append(f"""<section class="actual">
        <h3>{GROUPS[group]} {badge(r)}</h3>{issues}
        <small>动作原因　{escape(r['reason'])}</small>
        <h4>实际引用</h4><small>命中金标 {r['citation_hits']} · 来源一致 {r['source_matches']} · 共 {len(r['cited'])} 条</small>
        {refs(r['cited'], lookup, model['gold'])}
        <details class="rank"><summary>{title}</summary>{refs(r['top5'], lookup, model['gold'])}</details>{extra}
        <h4>实际回复</h4><div class="reply" tabindex="0">{escape(preds[group]['message'])}</div>
        </section>""")
    return f"""<details class="case" data-flags="{active}" data-topic="{topic}">
    <summary class="row"><small class="num">{n:03}</small><span class="topic">{topic} · {LABELS[kind]}</span>
    <span class="question">{escape(case["question"])}</span>{badge(old)}{badge(model)}
    <span class="arrow" aria-hidden="true">⌄</span></summary>
    <div class="body"><small>{escape(label["id"])}　{escape(label["title"])}</small>
    <h4>参考答复</h4><p class="reference">{escape(label["reference_answer"])}</p>
    <div class="evidence">{gold}</div>
    <h4>模型调用</h4><small>{escape(call_text(case['calls']))}</small>
    <div class="columns">{"".join(panels)}</div></div></details>"""


EXTRA_STYLE = """
.cards,.columns{grid-template-columns:repeat(3,minmax(0,1fr));row-gap:20px}
.cards article:nth-child(4){border-left:0}
.actual .error{display:block}
.hero p,.hero h1{overflow-wrap:anywhere}
@media(max-width:960px){
  .columns{grid-template-columns:1fr}
  .cards{grid-template-columns:1fr 1fr}
  .cards article:nth-child(odd){border-left:0}
  .cards article:nth-child(even){border-left:1px solid var(--line)}
}
@media(max-width:560px){
  .cards article:last-child{grid-column:auto}
  .cards .meter small,.cards article:last-child .meter small{display:none}
  .cards article{padding:0 8px}
  .cards .meter div{gap:2px;font-size:11px}
  .cards b,.cards h3{font-size:13px}
  .hero .rates{gap:10px}
  .hero .rates div{padding-right:0}
}
"""


def dashboard(metrics, cases, lookup):
    cards = "".join(card(k, label, metrics) for k, label in CARDS.items())
    rates = "".join(f'<div><span>{GROUPS[g]} · 综合通过率</span><strong>{percent(metrics[g]["overall"])}</strong>'
                    f'<span>{metrics[g]["passed"]} / 120 题</span></div>' for g in ("llm", "bge"))
    buttons = "".join(f'<button data-filter="{k}" aria-pressed="{"false" if k else "true"}">{label}</button>'
                      for k, label in FILTERS.items())
    topics = "".join(f"<option>{escape(t)}</option>" for t in metrics["llm"]["topic"])
    rows = "".join(case_html(n, c, lookup) for n, c in enumerate(cases, 1))
    calls = metrics["calls"]
    return f"""<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline';
script-src 'unsafe-inline'; base-uri 'none'; form-action 'none'">
<title>12345 政策问答 · 真实模型评测看板</title><style>{STYLE}{EXTRA_STYLE}</style></head>
<body><header><div class="wrap hero">
<div><div class="label">12345　/　热线政策知识问答</div><h1>真实模型评测看板</h1>
<p>{escape(metrics["model"])}　·　30 份政策　·　120 题</p>
<p>{calls["questions_with_success"]} 题至少成功调用一次　·　成功 {calls["successful"]}/{calls["total"]} 次</p></div>
<div class="rates">{rates}</div></div></header>
<main class="wrap"><section class="overview"><div class="cards">{cards}</div>
<details class="method"><summary>查看指标口径、调用异常处理和数据版本</summary>
{''.join(f'<p>{note}</p>' for note in NOTES)}
<small>冻结集　{metrics["dataset_id"]}<br>预测 SHA-256　{metrics["prediction_sha256"]}</small></details></section>
<section class="checks"><div class="tools"><h2>逐题核对 <small id="count" aria-live="polite"></small></h2>
<div class="fields"><select id="topic" aria-label="领域"><option value="">全部领域</option>{topics}</select>
<input type="search" id="search" placeholder="搜索问题、答复、文件名或编号" aria-label="搜索题目"></div></div>
<nav aria-label="按结果筛选">{buttons}</nav>
<div class="table"><div class="row heading"><span>序号</span><span>领域 · 题型</span><span>坐席问题</span>
<span>BGE</span><span>大模型组</span></div>{rows}
<p id="empty" hidden>未找到匹配题目，请调整筛选条件或搜索词。</p></div>
</section></main><script>{SCRIPT}</script></body></html>"""


def report(root=ROOT, output=None):
    output = output or root / "results" / "llm"
    require(output.resolve() not in {root.resolve(), (root / "results").resolve(), (root / "results/bge").resolve()},
            "choose a separate model output directory")
    metrics, cases, lookup = evaluate(root, output)
    detail = markdown(metrics)
    page = dashboard(metrics, cases, lookup)
    write_csv(output / "逐题结果.csv", cases)
    (output / "评测报告.md").write_bytes(detail.encode())
    (output / "评测看板.html").write_bytes(page.encode())
    (output / "metrics.json").write_bytes((json.dumps(metrics, ensure_ascii=False, indent=2) + "\n").encode())
    return metrics


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=ROOT)
    parser.add_argument("--output", type=Path, help="Directory containing the model predictions and environment JSON")
    args = parser.parse_args()
    results = report(args.root, args.output)
    print(json.dumps({k: results["llm"][k] for k in METRICS}, indent=2))

