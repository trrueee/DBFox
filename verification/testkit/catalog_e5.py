"""Local E5 ablation on public schema names. No network or product model loading."""
from collections import Counter
from contextlib import closing
from hashlib import file_digest
from pathlib import Path
import re
import sqlite3
import sys
from time import perf_counter

import numpy as np
import onnxruntime as ort
from tokenizers import Tokenizer

from verification.testkit.catalog_exploration import BLIND, MUSIC, retrieve, snapshots
from verification.tests.system.test_catalog_retrieval import _index


def encoder(folder):
    for name, expected in [
        ("model_quantized.onnx", "f80102d3f2a1229f387d3c81909990d8945513e347b0eab049f7de3c6f98c193"),
        ("tokenizer.json", "0b44a9d7b51c3c62626640cda0e2c2f70fdacdc25bbbd68038369d14ebdf4c39"),
    ]:
        with (folder / name).open("rb") as stream:
            if file_digest(stream, "sha256").hexdigest() != expected:
                raise ValueError(name)
    options = ort.SessionOptions()
    options.intra_op_num_threads = 4
    session = ort.InferenceSession(str(folder / "model_quantized.onnx"), options,
                                   providers=["CPUExecutionProvider"])
    tokenizer = Tokenizer.from_file(str(folder / "tokenizer.json"))
    tokenizer.enable_padding(pad_id=1, pad_token="<pad>")
    tokenizer.enable_truncation(max_length=512)

    def encode(texts):
        vectors = []
        for start in range(0, len(texts), 16):
            batch = tokenizer.encode_batch(texts[start:start + 16])
            ids = np.array([x.ids for x in batch], dtype=np.int64)
            mask = np.array([x.attention_mask for x in batch], dtype=np.int64)
            hidden, = session.run(None, dict(input_ids=ids, attention_mask=mask,
                                             token_type_ids=np.zeros_like(ids)))
            pooled = (hidden * mask[..., None].astype(np.float32)).sum(axis=1)
            vectors.append(pooled / np.linalg.norm(pooled, axis=1, keepdims=True))
        return np.concatenate(vectors)

    return encode


def readable(name):
    return re.sub(r"(?<=[a-z])(?=[A-Z])", " ", name).replace("_", " ").lower()


def fuse(*rankings):
    scores = Counter()
    for ranking in rankings:
        for rank, table in enumerate(ranking, 1):
            scores[table] += 1 / (60 + rank)
    return [name for name, _ in scores.most_common(5)]


def measure(encode, tables, cases, generated):
    names = list(tables)
    with closing(sqlite3.connect(":memory:")) as db:
        _index(db, tables)
        lexical = [list(retrieve(db, probes, True)) for probes in generated]
    questions = [[encode(["query: " + case[i]])[0] for case in cases] for i in (0, 1)]
    for fields in (False, True):
        start = perf_counter()
        documents = ["passage: " + readable(t) +
                     (": " + ", ".join(map(readable, tables[t])) if fields else "") for t in names]
        vectors = encode(documents)
        print(len(names), "fields", fields, "seconds", round(perf_counter()-start, 3), "bytes", vectors.nbytes)
        for lang, queries in zip(("zh", "en"), questions, strict=True):
            counts = Counter()
            for case, query, words in zip(cases, queries, lexical, strict=True):
                top = [names[i] for i in np.argsort(-(vectors @ query), kind="stable")[:5]]
                target = case[-1]
                counts["covered"] += len(target.intersection(top))
                counts["complete"] += int(target.issubset(top))
                if lang == "zh":
                    mixed = fuse(words, top)
                    counts["mixed_covered"] += len(target.intersection(mixed))
                    counts["mixed_complete"] += int(target.issubset(mixed))
                print(lang, top)
            print(lang, dict(counts))


if __name__ == "__main__":
    encode = encoder(Path(sys.argv[1]))
    for (tables, cases), generated in zip(snapshots(), (BLIND[:len(MUSIC)], BLIND[len(MUSIC):]), strict=True):
        measure(encode, tables, cases, generated)
