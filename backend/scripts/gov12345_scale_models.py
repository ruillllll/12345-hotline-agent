"""读取已缓存、经 SHA-256 核验的 BGE ONNX。"""

from __future__ import annotations

import hashlib
import json
import threading
from pathlib import Path

import numpy as np


class LocalBGE:
    def __init__(self, folder: Path):
        import onnxruntime as ort
        from tokenizers import Tokenizer

        self.meta = json.loads((folder / "model_manifest.json").read_text(encoding="utf-8"))
        for name, expected in self.meta["file_sha256"].items():
            candidate = (folder / name).resolve()
            if not candidate.is_relative_to(folder.resolve()) or hashlib.sha256(candidate.read_bytes()).hexdigest() != expected:
                raise ValueError("模型缓存路径或哈希无效")
        self.tokenizer = Tokenizer.from_file(str(folder / "tokenizer.json"))
        self.tokenizer.enable_truncation(max_length=512)
        self.tokenizer.enable_padding(pad_id=0, pad_token="[PAD]")
        options = ort.SessionOptions()
        options.intra_op_num_threads = 4
        options.inter_op_num_threads = 1
        self.session = ort.InferenceSession(str(folder / "onnx/model_int8.onnx"), sess_options=options,
                                            providers=["CPUExecutionProvider"])
        self.inputs = {item.name for item in self.session.get_inputs()}
        self.lock = threading.Lock()
        self.encoded = 0

    def encode(self, texts: list[str], *, query=False, batch_size=24, progress=False) -> np.ndarray:
        if not texts:
            return np.zeros((0, 512), dtype=np.float32)
        batches = []
        with self.lock:
            for start in range(0, len(texts), batch_size):
                selected = texts[start:start + batch_size]
                if query:
                    selected = [self.meta["query_instruction"] + text for text in selected]
                tokens = self.tokenizer.encode_batch(selected)
                inputs = {
                    "input_ids": np.asarray([token.ids for token in tokens], dtype=np.int64),
                    "attention_mask": np.asarray([token.attention_mask for token in tokens], dtype=np.int64),
                    "token_type_ids": np.asarray([token.type_ids for token in tokens], dtype=np.int64),
                }
                output = self.session.run(None, {key: value for key, value in inputs.items() if key in self.inputs})[0]
                vectors = output[:, 0, :] if output.ndim == 3 else output
                batches.append((vectors / np.maximum(np.linalg.norm(vectors, axis=1, keepdims=True), 1e-12)).astype(np.float32))
                self.encoded += len(selected)
                if progress and start % (batch_size * 20) == 0:
                    print(f"BGE {min(start + batch_size, len(texts))}/{len(texts)}", flush=True)
        return np.concatenate(batches)
