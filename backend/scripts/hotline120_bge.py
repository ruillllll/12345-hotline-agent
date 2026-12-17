"""Pre-encode only public documents and blind query variants with the project's local BGE."""
import argparse
import hashlib
import json
from pathlib import Path

import numpy as np

from scripts.hotline120_data import ROOT, dump, read_rows, require, sha, verify

CACHE = ROOT / ".cache"
INPUTS = CACHE / "bge-inputs.json"
VECTORS = CACHE / "bge.npz"
MODEL = "BAAI/bge-small-zh-v1.5"


def export_inputs():
    from app.gov12345.privacy import redact
    from app.gov12345.query_rewriter import rewrite_query
    from scripts.hotline120_db import corpus, scope

    frozen = verify(ROOT, ["corpus.jsonl", "questions.jsonl"])
    docs = ["\n".join(filter(None, (m.policy.title, m.policy.document_number, c.locator, c.text)))
            for m in corpus(ROOT) for c in m.clauses]
    queries = sorted({variant for row in read_rows(ROOT / "questions.jsonl")
                      for raw in (row["question"], redact(row["question"]))
                      for variant in rewrite_query(raw, scope()).queries})
    require(not set(docs).intersection(queries), "ambiguous encoding request")
    CACHE.mkdir(exist_ok=True)
    INPUTS.write_bytes(dump({"dataset_id": frozen["dataset_id"], "docs": docs, "queries": queries}).encode())
    print("clauses", len(docs), "query variants", len(queries))


def encode(model_dir):
    from scripts.gov12345_scale_models import LocalBGE

    model = LocalBGE(model_dir)
    require(model.meta["base_model"] == MODEL, "expected BGE small zh v1.5")
    inputs = json.loads(INPUTS.read_text(encoding="utf-8"))
    documents = model.encode(inputs["docs"], batch_size=12, progress=True)
    queries = model.encode(inputs["queries"], query=True, batch_size=12)
    keys = [sha(t) for t in inputs["docs"] + inputs["queries"]]
    vectors = np.concatenate([documents, queries])
    np.savez(VECTORS, keys=keys, vectors=vectors, dataset_id=inputs["dataset_id"], model=dump(model.meta))
    print(MODEL, vectors.shape, flush=True)


class CachedBGE:
    provider = MODEL
    dim = 512

    def __init__(self, frozen):
        with np.load(VECTORS, allow_pickle=False) as data:
            require(str(data["dataset_id"]) == frozen["dataset_id"], "BGE cache version mismatch")
            self.meta = json.loads(str(data["model"]))
            require(self.meta["base_model"] == MODEL, "wrong encoder")
            vectors = data["vectors"]
            require(vectors.shape == (len(data["keys"]), self.dim) and np.isfinite(vectors).all(),
                    "invalid cached embeddings")
            self.vectors = dict(zip(data["keys"].tolist(), vectors))
            self.digest = hashlib.sha256(vectors.tobytes()).hexdigest()

    async def embed(self, texts):
        return [self.vectors[sha(text)].tolist() for text in texts]


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("command", choices=("inputs", "encode"))
    parser.add_argument("--model-dir", type=Path)
    args = parser.parse_args()
    if args.command == "inputs":
        export_inputs()
    elif args.model_dir:
        encode(args.model_dir)
    else:
        parser.error("--model-dir is required")
