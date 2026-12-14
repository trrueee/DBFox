"""Optional local-model collection: observed tool feedback, no gold prompt injection."""
import argparse
from pathlib import Path

from training.model_lab import load_base, offline, snapshot_digest, tool_call
from training.scenarios import canonical
from .__main__ import emit, envelope
from .cases import cases
from .replay import BUDGET, LIMITS, TOOLS, Replay

PROPERTIES = {
    "query":{"type":"string"}, "tables":{"type":"array","items":{"type":"string"}}, "sql":{"type":"string"},
    "validation_artifact_id":{"type":"string"}, "result_artifact_id":{"type":["string","null"]},
    "rows":{"type":"array","items":{"type":"array"}}, "citations":{"type":"array","items":{"type":"string"}},
    "status":{"type":"string","enum":["answered","abstain"]}, "reason":{"type":["string","null"]},
}
DESCRIPTIONS = {
    "schema_list":"List available table names.", "schema_search":"Search table and column identifiers.",
    "schema_inspect":"Inspect fields for exact table names.", "sql_validate":"Check read-only SQLite SQL.",
    "sql_execute_readonly":"Consume a single-use validated query, then return a result artifact and observed rows.",
    "submit_answer":"Return answered with observed rows and their artifact ID as the only citation, reason=null. "
                    "For abstain use no rows, citations or artifact and a reason code: "
                    "missing_control_and_attribution or insufficient_information.",
}


def collect(case,predict):
    r=Replay(case)
    tools=[{"type":"function","function":{"name":k,"description":DESCRIPTIONS[k],
            "parameters":{"type":"object","properties":{x:PROPERTIES[x] for x in sorted(v)},
                          "required":sorted(v),"additionalProperties":False}}} for k,v in TOOLS.items()]
    prompt=[{"role":"system","content":"Return one tool call per turn. Use real observations and never invent evidence."},
            {"role":"user","content":case.question+("\nPrevious run: "+canonical(r.events) if r.events else "")}]
    used=0
    output=[]
    for _ in range(BUDGET["actions"]):
        proposal=predict(prompt,tools,LIMITS["total_inout_tokens"]-used)
        if proposal is None:
            break
        raw,tokens=proposal
        if tokens<1 or used+tokens>LIMITS["total_inout_tokens"] or len(raw.encode("utf-8"))>8192:
            break
        used+=tokens
        output.append(raw)
        call=tool_call(raw)
        r.step(raw)
        if r.final is not None:
            break
        if call:
            prompt += [{"role":"assistant","tool_calls":[{"type":"function","function":call}]},
                       {"role":"tool","content":canonical(r.events[-1])}]
        else:
            prompt += [{"role":"assistant","content":raw},{"role":"user","content":"Invalid call. Return one JSON tool call."}]
    return output


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--base",type=Path,required=True)
    p.add_argument("--adapter",type=Path)
    p.add_argument("--device",choices=("cpu","cuda"),default="cpu")
    p.add_argument("--out",type=Path,required=True)
    a=p.parse_args()
    if a.out.exists() or not a.base.is_dir() or (a.adapter and not a.adapter.is_dir()):
        raise ValueError("Require reviewed local model paths and new output")
    offline()
    import torch
    from transformers.generation import GenerationConfig
    if a.device=="cuda" and not torch.cuda.is_available():
        raise ValueError("CUDA is not available")
    tok,model=load_base(a.base)
    model.to(a.device)
    model.generation_config=GenerationConfig()
    if a.adapter:
        from peft import PeftModel
        model=PeftModel.from_pretrained(model,str(a.adapter),is_trainable=False)
    model.eval()
    length=min(LIMITS["context"],getattr(model.config,"max_position_embeddings",LIMITS["context"]))
    def predict(messages,tools,remaining):
        rendered=tok.apply_chat_template(messages,tools=tools,tokenize=False,add_generation_prompt=True,
                                         enable_thinking=False)
        ids=tok.encode(rendered,add_special_tokens=False)
        cap=min(length-len(ids),remaining-len(ids),LIMITS["new_tokens"])
        if cap<1:
            return None
        x=torch.tensor([ids],device=a.device)
        with torch.inference_mode():
            out=model.generate(input_ids=x,attention_mask=torch.ones_like(x),do_sample=False,max_new_tokens=cap,
                               pad_token_id=tok.pad_token_id,eos_token_id=tok.eos_token_id)[0,len(ids):]
        raw=tok.decode(out.tolist(),skip_special_tokens=False)
        if tok.eos_token and raw.endswith(tok.eos_token):
            raw=raw[:-len(tok.eos_token)]
        return raw,len(ids)+len(out)
    suite=cases()
    emit(a.out,{**envelope(suite),"origin":"unverified_recorded_model","arm":"adapter" if a.adapter else "base",
                "base_sha256":snapshot_digest(a.base)["sha256"],
                "adapter_sha256":snapshot_digest(a.adapter)["sha256"] if a.adapter else None,
                "decoding":{"strategy":"greedy","device":a.device,**LIMITS},
                "cases":{c.key:collect(c,predict) for c in suite}})


if __name__=="__main__":
    main()
