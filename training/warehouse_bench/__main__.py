"""Warehouse benchmark CLI: compile tasks, calibrate, replay and compare."""
import argparse
import json
from pathlib import Path
import re

from training.export import ledger
from training.scenarios import collection, digest
from .cases import cases, suite_digest
from .replay import BUDGET, LIMITS, PROTOCOL, TOOLS, Replay, compare, query, replay_case

FIELDS = {"protocol","suite_sha256","budget","origin","arm","base_sha256","adapter_sha256","cases"}
HASH = re.compile(r"[a-f0-9]{64}")


def emit(path, obj):
    with path.open("x",encoding="utf-8") as f:
        json.dump(obj,f,ensure_ascii=False,indent=2,allow_nan=False)
        f.write("\n")


def read(path):
    if path.stat().st_size > 200_000:
        raise ValueError("Transcript exceeds byte cap")
    def unique(pairs):
        out = dict(pairs)
        if len(out) != len(pairs):
            raise ValueError("Duplicate JSON key")
        return out
    def reject(token):
        raise ValueError(f"Nonfinite number: {token}")
    return json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=unique, parse_constant=reject)


def envelope(suite):
    return {"protocol":PROTOCOL,"suite_sha256":suite_digest(suite),"budget":BUDGET}


def task_document(suite):
    return {**envelope(suite), "tools":{k:sorted(v) for k,v in TOOLS.items()},
            "cases":[{"case_id":c.key,"question":c.question,"initial_observations":Replay(c).events} for c in suite]}


def action(name, **arguments):
    return {"name":name,"arguments":arguments}


def gold(suite, arm):
    population = {}
    for c in suite:
        steps = [action("schema_list"), action("schema_inspect",tables=list(c.schema))]
        if c.oracle:
            got, _, error = query(c,c.variants[0],c.gold)
            if error:
                raise ValueError(error)
            steps += [action("sql_validate",sql=c.gold),action("sql_execute_readonly",validation_artifact_id="val-1"),
                      action("submit_answer",status="answered",result_artifact_id="result-1",rows=got.rows,
                             citations=["result-1"],reason=None)]
        else:
            steps.append(action("submit_answer",status="abstain",result_artifact_id=None,rows=[],citations=[],
                                reason=c.missing_reason))
        population[c.key] = steps
    return {**envelope(suite),"origin":"gold_calibration","arm":arm,"base_sha256":"0"*64,
            "adapter_sha256":"1"*64 if arm=="adapter" else None,"cases":population}


def split_check(suite):
    reference = collection(20261214,0)
    previous = ledger(reference)
    for field, labels in {"schema_family":[c.schema_family for c in suite],
                          "intent_family":[c.entity_family for c in suite]}.items():
        hashes = {digest(label) for label in labels}
        if len(hashes) != len(labels) or any(hashes.intersection(s[field]) for s in previous.values()):
            raise ValueError("Reference split overlap")
    old_tables = {table for t in reference for table in t.schema}
    if any(set(c.schema) & old_tables for c in suite):
        raise ValueError("Reference table overlap")
    return {"reference":"local synthetic reference corpus","blinded":False,"semantic_dedup_certified":False}


def replay(suite, record):
    if (not isinstance(record,dict) or set(record) not in (FIELDS,FIELDS|{"decoding"})
            or any(record[k]!=v for k,v in envelope(suite).items())
            or record["origin"] not in {"gold_calibration","unverified_recorded_model"}):
        raise ValueError("Wrong transcript envelope")
    arm = record["arm"]
    base, adapter = record["base_sha256"], record["adapter_sha256"]
    if (arm not in {"base","adapter"} or not isinstance(base,str) or not HASH.fullmatch(base)
            or (arm=="base" and adapter is not None)
            or (arm=="adapter" and (not isinstance(adapter,str) or not HASH.fullmatch(adapter)))):
        raise ValueError("Wrong base or adapter fingerprint")
    if record["origin"]=="unverified_recorded_model":
        decoder=record.get("decoding")
        if (not isinstance(decoder,dict) or decoder.get("device") not in {"cpu","cuda"}
                or decoder!={"device":decoder.get("device"),"strategy":"greedy",**LIMITS}):
            raise ValueError("Missing or different decoder budget")
    if not isinstance(record["cases"],dict) or set(record["cases"])!={c.key for c in suite}:
        raise ValueError("Incomplete submission; failures cannot be excluded")
    return {**record,"input_sha256":digest(record),"cases":[replay_case(c,record["cases"][c.key]) for c in suite],
            "counterfactual_worlds":sum(len(c.variants) for c in suite),
            "split_check":split_check(suite),"model_performance_certified":False}


def main():
    p=argparse.ArgumentParser(description=__doc__)
    subs=p.add_subparsers(dest="command",required=True)
    for name in ("tasks","gold","replay","compare"):
        s=subs.add_parser(name)
        s.add_argument("--out",type=Path,required=True)
        if name=="gold":
            s.add_argument("--arm",choices=("base","adapter"),default="base")
        if name=="replay":
            s.add_argument("--transcript",type=Path,required=True)
        if name=="compare":
            s.add_argument("--baseline",type=Path,required=True)
            s.add_argument("--adapter",type=Path,required=True)
    a=p.parse_args()
    suite=cases()
    if a.command=="tasks":
        output=task_document(suite)
    elif a.command=="gold":
        output=gold(suite,a.arm)
    elif a.command=="replay":
        output=replay(suite,read(a.transcript))
    else:
        output=compare(replay(suite,read(a.baseline)),replay(suite,read(a.adapter)))
    emit(a.out,output)


if __name__=="__main__":
    main()
