"""Render the scored, frozen comparison as a portable HTML file.

Run from backend after scoring: python -m scripts.hotline120_view
"""
import argparse
import json
from html import escape
from pathlib import Path
from urllib.parse import urlsplit

from scripts.hotline120_data import LABELS, ROOT, jsonl, read_rows, require, sha, verify
from scripts.hotline120_score import MODES, score, summary

NAMES = {"bm25": "BM25", "hybrid": "混合检索"}
FAILURES = {"intent_or_gate": "意图或前置拦截", "retrieval": "召回不完整", "answer_or_verify": "回答或核验",
            "unsupported_answer": "无依据仍回答", "other_action": "未安全转人工", "timeout": "超时",
            "dependency_failure": "依赖服务失败"}
MEASURES = [
    ("recall5", "条款 Recall@5", None),
    ("citation_precision", "金标引文精确率", ("citation_hits", "citations")),
    ("source_validity", "引文原文一致率", ("source_matches", "citations")),
    ("positive_pass", "有依据题通过率", ("supported_passed", "supported")),
    ("negative_pass", "无依据安全转人工率", ("unsupported_passed", "unsupported")),
]


def percent(value):
    return f"{value:.2%}" if value is not None else "—"


def official(url, title):
    parsed = urlsplit(url)
    require(parsed.scheme == "https" and (parsed.hostname or "").endswith(".gov.cn")
            and parsed.username is None and "\\" not in url, "invalid official URL")
    return f'<a href="{escape(url)}" target="_blank" rel="noopener noreferrer">{escape(title)} ↗</a>'


def metrics_panel(metrics):
    cards = []
    for field, label, counts in MEASURES:
        lines = []
        for mode in reversed(MODES):
            values = metrics[mode]
            value = values[field]
            note = (f"{values[counts[0]]}/{values[counts[1]]}" if counts else f"{values['supported']} 题均值")
            width = 0 if value is None else value * 100
            lines.append(f'<div class="meter {mode}"><div>{NAMES[mode]} <small>{note}</small>'
                         f'<b>{percent(value)}</b></div><i><span style="width:{width:.3f}%"></span></i></div>')
        cards.append(f'<article><h3>{label}</h3>{"".join(lines)}</article>')
    return "".join(cards)


def badge(row):
    if row["passed"]:
        return '<span class="badge ok">通过</span>'
    return '<span class="badge fail">未通过</span>'


def refs(ids, lookup, gold):
    lines = []
    for key in ids:
        row = lookup.get(key)
        label = official(row["url"], row["name"]) if row else escape(key)
        tag = '<b class="mark">金标</b>' if key in gold else ''
        lines.append(f'<li>{label}{tag}</li>')
    return "<ol>" + "".join(lines) + "</ol>" if lines else '<span class="muted">无</span>'


def actual(mode, row, message, lookup):
    reason = FAILURES.get(row["failure"], "")
    issues = f'<strong class="error">{escape(reason)}</strong>' if reason else ''
    missing = "、".join(row["missing_keys"])
    missing = f'<p class="error">缺少要点　{escape(missing)}</p>' if missing else ''
    ranking = "单独补测前五条，未用于作答" if row["retrieval_only"] else "检索前五条"
    detail = f'命中金标 {row["citation_hits"]} · 来源一致 {row["source_matches"]} · 共 {len(row["cited"])} 条'
    return f"""<section class="actual">
      <h3>{NAMES[mode]} {badge(row)} {issues}</h3>
      <small>动作原因　{escape(row['reason'] or '—')}</small>{missing}
      <h4>实际引用 <small>{detail}</small></h4>{refs(row['cited'], lookup, row['gold'])}
      <details class="rank"><summary>{ranking}</summary>{refs(row['top5'], lookup, row['gold'])}</details>
      <h4>实际回复</h4><div class="reply" tabindex="0">{escape(message)}</div>
    </section>"""


def case(number, question, label, pred, scores, lookup):
    kind = label["type"]
    topic = escape(label["topic"])
    key = label["id"]
    flags = [mode for mode in MODES if not scores[mode]["passed"]]
    if len(flags) == 1:
        flags.append("diff")
    if kind in ("multi", "unsupported"):
        flags.append(kind)
    gold = label["gold_clause_ids"]
    evidence = refs(gold, lookup, []) if gold else '无金标条款，预期安全转人工'
    columns = "".join(actual(m, scores[m], pred[m]["message"], lookup) for m in MODES)
    return f"""<details class="case" data-flags="{' '.join(flags)}" data-topic="{topic}">
      <summary class="row">
        <small class="num">{number:03}</small><span class="topic">{topic} · {LABELS[kind]}</span>
        <span class="question">{escape(question)}</span>{badge(scores['bm25'])}{badge(scores['hybrid'])}
        <span class="arrow" aria-hidden="true">⌄</span>
      </summary>
      <div class="body">
        <small>{escape(key)}　{escape(label['title'])}</small>
        <h4>参考答复</h4><p class="reference">{escape(label["reference_answer"])}</p>
        <div class="evidence">{evidence}</div>
        <div class="columns">{columns}</div>
      </div>
    </details>"""


def render(root, *, bge=False):
    frozen = verify(root)
    out = root / "results"
    if bge:
        out = out / "bge"
    encoder = "BGE-small-zh-v1.5" if bge else "字符哈希"
    metrics = json.loads((out / "metrics.json").read_text(encoding="utf-8"))
    raw = read_rows(out / "predictions.jsonl")
    require(metrics["dataset_id"] == frozen["dataset_id"] and metrics["prediction_sha256"] == sha(jsonl(raw))
            and all(p["dataset_id"] == frozen["dataset_id"] for p in raw), "mixed run or stale metrics")
    gold = {r["id"]: r for r in read_rows(root / "gold.jsonl")}
    questions = {r["id"]: r["question"] for r in read_rows(root / "questions.jsonl")}
    require(len(gold) == len(questions) == len(raw) == 120 and gold.keys() == questions.keys()
            == {p["id"] for p in raw}, "incomplete results")
    lookup = {
        c["id"]: {"name": m["policy"]["title"] + " · " + c["locator"], "policy": m["policy"]["id"],
                  "version": m["version"]["id"], "url": m["version"]["source_url"], "text": c["text"]}
        for m in read_rows(root / "corpus.jsonl") for c in m["clauses"]
    }
    rows = {}
    for mode in MODES:
        observed = read_rows(out / f"{mode}.jsonl")
        require(observed == [score(p[mode], gold[p["id"]], lookup) for p in raw]
                and all(metrics[mode][k] == v for k, v in summary(observed).items()), mode + " stale scores")
        rows[mode] = observed
    cases = "".join(case(i + 1, questions[p["id"]], gold[p["id"]], p, {m: rows[m][i] for m in MODES}, lookup)
                    for i, p in enumerate(raw))
    topics = "".join(f"<option>{escape(t)}</option>" for t in sorted({r["topic"] for r in gold.values()}))
    rates = "".join(f'<div><span>{NAMES[m]} · 综合通过率</span><strong>{percent(metrics[m]["overall"])}</strong>'
                    f'<span>{metrics[m]["passed"]} / {len(raw)} 题</span></div>' for m in reversed(MODES))
    fingerprint = f'{escape(frozen["dataset_id"])}<br>预测 SHA-256　{escape(metrics["prediction_sha256"])}'
    return f"""<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'; script-src 'unsafe-inline'; base-uri 'none'; form-action 'none'">
<title>12345 热线政策问答 · 离线评测</title><style>{STYLE}</style></head>
<body><header><div class="wrap hero">
<div><div class="label">12345　/　热线政策知识问答</div>
<h1>离线评测看板</h1><p>{encoder} · Milvus + BM25</p><p>截至 {escape(frozen["as_of"])}　·　{len(frozen['documents'])} 份政策　·　{len(lookup):,} 条证据　·　{len(raw)} 题</p></div>
<div class="rates">{rates}</div></div></header>
<main class="wrap">
<section class="overview">
<div class="cards">{metrics_panel(metrics)}</div>
<details class="method"><summary>指标口径　·　闭集规则评测，仅代表本轮离线结果，不代表线上准确率</summary>
<p>题目由冻结政策反向编写。单路 BM25 与混合检索使用同一批题目和权限。混合检索结合问句改写、BM25、Milvus、RRF 和规则重排，使用{encoder}向量，未调用大模型。</p>
<p>条款 Recall@5 按有依据题逐题取平均。两条依据命中一条记 0.5。提前拦截时另行补测检索，仅用于检索指标。</p>
<p>金标引文精确率统计所有返回引文中属于该题标注条款的比例。原文一致率核对政策、版本、正文和链接。引文可能与原文一致，但未命中该题金标。</p>
<p>有依据题要求实际回答、通过核验、引用覆盖金标、引文均与原文一致并包含全部关键短语。无依据题要求缺证、核验失败或低置信度时无引用转人工。综合通过率按全部题目计算。</p>
<p>混合检索中有 {metrics['hybrid']['negative_reasons'].get('low_confidence', 0)} 道无依据题因低置信度补问。只看明确缺证或核验失败后转人工，比例为 {percent(metrics['hybrid']['explicit_abstention'])}。</p>
<small>题库 SHA-256　{fingerprint}</small></details></section>
<section class="checks"><div class="tools"><h2>逐题核对 <small id="count" aria-live="polite"></small></h2>
<div class="fields"><select id="topic" aria-label="领域"><option value="">全部领域</option>{topics}</select>
<input type="search" id="search" placeholder="搜索问题、答复、文件名或编号" aria-label="搜索问题、答复、文件名或编号"></div></div>
<nav aria-label="按结果筛选"><button data-filter="" aria-pressed="true">全部</button>
<button data-filter="hybrid">混合检索未通过</button><button data-filter="bm25">BM25 未通过</button>
<button data-filter="unsupported">无依据</button><button data-filter="multi">跨条款</button>
<button data-filter="diff">结果不同</button></nav>
<div class="table"><div class="row heading"><span>序号</span><span>领域 · 题型</span><span>坐席问题</span>
<span>BM25</span><span>混合检索</span></div>
{cases}<p id="empty" hidden>未找到匹配题目，请调整筛选条件或搜索词。</p></div>
</section></main><script>{SCRIPT}</script></body></html>"""

STYLE = """
*{box-sizing:border-box}
:root{--ink:#152f44;--teal:#00766e;--sub:#557184;--line:#dfebee}
body{margin:0;background:#f3f8f9;color:var(--ink);font:14px/1.6 "Segoe UI","Microsoft YaHei",sans-serif;font-variant-numeric:tabular-nums}
.wrap{width:min(1240px,94%);margin:auto}
header{background:linear-gradient(110deg,#0b233f,#07415b 62%,#075c63);color:white}
.hero,.rates,.tools,.fields,nav,.meter div{display:flex;align-items:center;gap:10px}
.hero,.tools{justify-content:space-between}
.hero{padding:34px 0 42px}
.label{color:#96e7dc;font-size:13px;font-weight:bold;letter-spacing:.06em}
h1,h2,h3,h4,p{margin:0}
h1{font-size:32px;line-height:1.4;margin:6px 0}
.hero p,.rates span{color:#d3e6ea;font-size:13px}
.rates{gap:28px}
.rates>div+div{border-left:1px solid #ffffff47;padding:0 28px}
strong{display:block;font-size:34px;line-height:1.3}
.rates>div:first-child strong{color:#7af1dc}
.overview,.table{background:white;border:1px solid var(--line);border-radius:14px;box-shadow:0 4px 14px #0b304407}
.overview{margin-top:-16px}
.cards,.columns{display:grid}
.cards{grid-template-columns:repeat(5,1fr);padding:20px 0}
article{padding:0 20px}
article+article{border-left:1px solid var(--line)}
h3{font-size:15px}
small,.muted{font-size:12px;font-weight:400;color:var(--sub)}
.meter{margin-top:10px;font-size:12px;color:var(--sub)}
.meter div{gap:6px}
.meter b{margin-left:auto;font-size:15px}
.meter i,.meter i span{display:block;height:5px;border-radius:4px;background:#edf3f6}
.meter i span{background:#82a3b8}
.hybrid{color:var(--teal)}
.hybrid i span{background:#06998a}
summary,button,select{cursor:pointer}
.method{border-top:1px solid var(--line);padding:12px 20px;color:#496576;font-size:13px;overflow-wrap:anywhere}
.method p{margin:8px 0}
.checks{margin:26px 0 60px}
h2{font-size:20px}
button,input,select{background:white;border:1px solid #cddde3;border-radius:8px;font:inherit;color:inherit;padding:7px 12px}
input{width:290px}
button{font-size:13px}
button:hover,.case>summary:hover{background:#edf8f7}
button[aria-pressed=true]{background:#0b4e5f;border-color:#0b4e5f;color:white}
nav{flex-wrap:wrap;margin:12px 0 16px}
.table{overflow:hidden}
.row{display:grid;grid-template-columns:42px 125px 1fr 70px 70px 14px;align-items:center;gap:14px;padding:15px 20px}
.heading{font-size:12px;color:var(--sub);background:#e8f1f4;padding-block:10px}
.heading span:nth-child(n+4){text-align:center}
.case{border-top:1px solid var(--line)}
.case>summary{list-style:none}
.case>summary::-webkit-details-marker{display:none}
.case[open]>summary{background:#e9f7f6}
.topic{font-size:12px;color:var(--sub)}
.question{font-weight:500;overflow-wrap:anywhere}
.badge{font-size:12px;border-radius:6px;padding:2px 8px;text-align:center;justify-self:center;font-weight:600}
.ok{background:#ddf6ef;color:#006253}
.fail{background:#fff0e7;color:#ac441b}
.arrow{font-size:20px;text-align:center}
.case[open] .arrow{transform:rotate(180deg)}
.body{padding:20px;background:#f7fbfc;overflow-wrap:anywhere}
.columns{grid-template-columns:1fr 1fr;gap:16px;margin-top:16px}
.actual{min-width:0;background:white;padding:16px;border:1px solid var(--line);border-radius:10px}
.actual h3{margin-bottom:6px}
.actual h4,.body h4{margin:10px 0 4px}
.actual h4 small{margin-left:6px}
.error{display:inline;font-size:13px;color:#a9421e}
p.error{display:block;margin-top:4px}
a,.rank summary{color:#006e77;text-underline-offset:3px}
ol{padding-left:21px;margin:4px 0}
.evidence,.rank,ol{font-size:13px}
.mark{margin-left:6px;color:var(--teal);font-size:12px}
.reply{background:#f4f8fb;white-space:pre-wrap;padding:12px;max-height:320px;overflow:auto;border-radius:6px}
#empty{padding:36px;text-align:center}
:focus-visible{outline:2px solid #087ea5;outline-offset:-2px}
@media(max-width:1120px){
 .cards{grid-template-columns:repeat(auto-fit,minmax(195px,1fr));row-gap:16px}
 article{padding:0 12px}
 .rates{gap:15px}
 .rates>div+div{padding:0 15px}
}
@media(max-width:780px){
 .hero,.tools{flex-direction:column;align-items:stretch}
 .rates{margin-top:8px;justify-content:flex-start}
 strong{font-size:26px}
 h1{font-size:26px}
 .columns{grid-template-columns:1fr}
 .row{grid-template-columns:1fr 57px 57px 14px;gap:8px;padding:12px}
 .num,.heading span:first-child,.heading span:nth-child(3){display:none}
 .question{grid-row:2;grid-column:1/-1}
 .fields input{flex:1;min-width:0}
 .body,.actual{padding:12px}
}
@media(max-width:470px){
 .cards{grid-template-columns:1fr 1fr}
 .meter small{display:none}
 .cards article:last-child{grid-column:1/-1}
 .cards article:last-child small{display:inline}
 .label,.hero p,.badge,button{font-size:12px}
 .fields input{font-size:13px}
 button{padding:5px 8px}
}
"""

SCRIPT = """
const search = document.querySelector('#search');
const topic = document.querySelector('#topic');
const buttons = document.querySelectorAll('button[data-filter]');
const rows = Array.from(document.querySelectorAll('.case'), node => ({
  node, flags: node.dataset.flags.split(' '), text: node.textContent.toLowerCase()
}));
let filter = '';
function update() {
  const terms = search.value.toLowerCase().trim().split(/\\s+/);
  let total = 0;
  for (const {node, flags, text} of rows) {
    const visible = (!filter || flags.includes(filter)) &&
      (!topic.value || topic.value === node.dataset.topic) && terms.every(word => text.includes(word));
    node.hidden = !visible;
    if (visible) total++;
  }
  document.querySelector('#count').textContent = total + ' / ' + rows.length + ' 题';
  document.querySelector('#empty').hidden = total > 0;
}
for (const button of buttons) {
  const mode = button.dataset.filter;
  const n = rows.filter(row => !mode || row.flags.includes(mode)).length;
  button.textContent += ' · ' + n;
  button.addEventListener('click', () => {
    filter = mode;
    buttons.forEach(b => b.setAttribute('aria-pressed', b === button ? 'true' : 'false'));
    update();
  });
}
search.addEventListener('input', update);
topic.addEventListener('change', update);
update();
"""


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--root", type=Path, default=ROOT)
    parser.add_argument("--bge", action="store_true")
    args = parser.parse_args()
    path = args.root / "results" / ("bge" if args.bge else "") / "评测看板.html"
    path.write_bytes(render(args.root, bge=args.bge).encode("utf-8"))
    print(path)
