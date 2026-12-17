"""Build a document-only corpus and a separately scored, frozen 12345 question set."""
import argparse
import csv
import hashlib
import json
import re
from datetime import date
from pathlib import Path
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parents[1] / "evaluation" / "hotline120"
AS_OF = "2026-12-16"
TOPICS = {"H": "住房与市政", "L": "劳动与民生", "M": "消费与出行"}
FILES = ("corpus.jsonl", "questions.jsonl", "gold.jsonl")
IDS = {f"{group}{i:02}" for group in TOPICS for i in range(1, 11)}
LABELS = {"fact": "事实", "condition": "条件", "procedure": "流程", "deadline": "时限",
          "multi": "跨条款", "unsupported": "无依据"}


def sha(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def dump(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def jsonl(values):
    return "".join(dump(row) + "\n" for row in values)


def read_rows(path):
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


def require(condition, message):
    if not condition:
        raise ValueError(message)


def manifest(doc):
    code = doc["id"]
    address = urlsplit(doc["url"])
    require(code in IDS and address.scheme == "https" and (address.hostname or "").endswith(".gov.cn")
            and address.username is None and address.password is None, f"{code} official source")
    for field in ("published_on", "effective_from"):
        require(doc.get(field) and date.fromisoformat(doc[field]) <= date.fromisoformat(AS_OF), f"{code} {field}")
    require(doc["level"] == "national" and doc["title"] and doc["issuer"], f"{code} national scope")
    policy_id = "hl120-" + code.lower()
    version = policy_id + "-v1"
    clauses = []
    distinct = set()
    for i, row in enumerate(doc["clauses"], 1):
        loc, text = row["locator"], row["text"]
        require(loc and loc not in distinct and 1 < len(text) <= 8000 and text.strip() == text,
                f"{code} clause {loc}")
        distinct.add(loc)
        match = re.fullmatch(r"第(.+?)条", loc)
        clauses.append({"id": f"{version}-c{i:03}", "policy_version_id": version,
                        "locator": loc, "article_number": match[1] if match else None, "text": text})
    require(1 <= len(clauses) <= 300, f"{code} clause count")
    snapshot = "\n\n".join(c["text"] for c in clauses)
    return {
        "assignment_id": "wuhu-policy",
        "policy": {
            "id": policy_id, "title": doc["title"], "kind": doc["kind"],
            "issuing_authority": doc["issuer"], "jurisdiction_code": "cn",
            "document_number": doc.get("document_number"), "level": doc["level"],
            "applicable_region_codes": ["wuhu"], "business_line": "policy-consultation",
            "department_id": "hotline-center", "matter_codes": ["general-policy"], "data_classes": ["public_policy"],
        },
        "version": {
            "id": version, "policy_id": policy_id, "version": 1, "source_url": doc["url"],
            "source_sha256": sha(snapshot), "published_on": doc["published_on"],
            "effective_from": doc["effective_from"],
        },
        "source_text": snapshot, "clauses": clauses,
    }


def examples(doc, record):
    code = doc["id"]
    refs = {c["locator"]: c for c in record["clauses"]}
    require(len(doc["questions"]) == 4, f"{code} expected four questions")
    single = set()
    for index, row in enumerate(doc["questions"]):
        text, answer = row["question"].strip(), row["answer"].strip()
        kind, gold, keys = row["type"], row["gold"], row["keys"]
        count = 1 if index < 3 else 0 if int(code[1:]) <= 6 else 2
        require(text and answer and kind in LABELS and
                count == len(gold) == len(set(gold)) and set(gold) <= refs.keys() and
                (kind == "unsupported") == (count == 0) and (kind == "multi") == (count == 2),
                f"{code} invalid labels {text}")
        if count == 1:
            single.update(gold)
        evidence = [refs[g] for g in gold]
        require(isinstance(keys, list) and len(set(keys)) == len(keys) and
                all(len(k.strip()) >= 2 and k in answer and any(k in c["text"] for c in evidence) for k in keys) and
                all(any(k in c["text"] for k in keys) for c in evidence),
                f"{code} keys must match every cited article {text} {keys}")
        qid = "Q-" + sha(text)[:10].upper()
        yield ({"id": qid, "question": text},
               {"id": qid, "topic": TOPICS[code[0]], "source_id": code, "type": kind,
                "reference_answer": answer, "expected_action": "answer" if count else "abstain",
                "gold_clause_ids": [c["id"] for c in evidence], "locators": gold, "keys": keys,
                "source_url": doc["url"], "title": doc["title"], "source_sha256": record["version"]["source_sha256"]})
    require(len(single) == 3, f"{code} duplicate single article")


def build(root):
    docs = [json.loads(path.read_text(encoding="utf-8-sig")) for path in sorted((root / "source").glob("*.json"))]
    require(len(docs) == len(IDS) and {doc["id"] for doc in docs} == IDS, "expected H/L/M01-10")
    records, pairs, summaries = [], [], []
    for doc in docs:
        record = manifest(doc)
        records.append(record)
        pairs.extend(examples(doc, record))
        summaries.append({"id": doc["id"], "title": doc["title"], "issuer": doc["issuer"],
                          "clauses": len(record["clauses"]), **record["version"]})
    for key in ("title", "source_url", "source_sha256"):
        require(len({s[key] for s in summaries}) == len(IDS), "duplicate " + key)
    require(len({q["id"] for q, _ in pairs}) == 120, "duplicate question")
    pairs.sort(key=lambda pair: pair[0]["id"])
    data = [records, [q for q, _ in pairs], [g for _, g in pairs]]
    hashes = {}
    for name, dataset in zip(FILES, data):
        content = jsonl(dataset)
        (root / name).write_bytes(content.encode("utf-8"))
        hashes[name] = sha(content)
    freeze = {"as_of": AS_OF, "sha256": hashes, "documents": summaries, "total": len(pairs),
              "clauses": sum(s["clauses"] for s in summaries), "dataset_id": sha(dump(hashes))}
    (root / "freeze.json").write_bytes((json.dumps(freeze, ensure_ascii=False, indent=2) + "\n").encode())
    with (root / "评测题库.csv").open("w", encoding="utf-8-sig", newline="") as out:
        writer = csv.writer(out)
        writer.writerow(["编号", "领域", "题型", "坐席问题", "参考答复或拒答原因", "依据条款", "原文要点",
                         "文件编号", "出题文件", "官方来源", "条款ID"])
        for q, g in sorted(pairs, key=lambda p: (p[1]["source_id"], p[1]["type"])):
            writer.writerow([q["id"], g["topic"], LABELS[g["type"]], q["question"], g["reference_answer"],
                             "、".join(g["locators"]), " ｜ ".join(g["keys"]), g["source_id"], g["title"],
                             g["source_url"], " | ".join(g["gold_clause_ids"])])
    table = ["# 12345 热线评测政策清单", "",
             "日期取对应版本的公布与施行信息。快照保留分条正文，原页及修订说明请点文件名查阅。每份 4 题。",
             "", "|编号|文件及官网来源|发布机关|公布日|施行日|条款数|", "|---|---|---|---|---|---:|"]
    for doc, s in zip(docs, summaries):
        table.append(f"|{doc['id']}|[{doc['title']}]({doc['url']})|{doc['issuer']}|"
                     f"{doc['published_on']}|{doc['effective_from']}|{s['clauses']}|")
    (root / "文档清单.md").write_bytes(("\n".join(table) + "\n").encode())
    return freeze


def verify(root, names=FILES):
    frozen = json.loads((root / "freeze.json").read_text(encoding="utf-8"))
    require(frozen["as_of"] == AS_OF and frozen["dataset_id"] == sha(dump(frozen["sha256"])), "freeze mismatch")
    for name in names:
        content = (root / name).read_text(encoding="utf-8")
        require(sha(content) == frozen["sha256"][name], f"{name} differs from frozen set")
    return frozen


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("command", choices=["build", "verify"])
    parser.add_argument("--root", type=Path, default=ROOT)
    args = parser.parse_args()
    if args.command == "build":
        build(args.root)
    summary = verify(args.root)
    print(summary["dataset_id"], "documents", len(summary["documents"]), "clauses", summary["clauses"],
          "questions", summary["total"])
