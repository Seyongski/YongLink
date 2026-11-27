"""Opt-in transcript import and official headless usage normalization.
Never includes prompts, responses, account identifiers or thinking text in output.
"""
import argparse
import json
from pathlib import Path
import sys

TOKEN_FIELDS = ("input_tokens", "output_tokens", "thinking_tokens", "cache_read_tokens", "total_tokens")

def number(value):
    return value if type(value) is int and value >= 0 else None

def normalize_headless(payload, model_id=None):
    if payload.get("command") or payload.get("status") != "SUCCESS":
        raise ValueError("not a successful inference result")
    usage = payload.get("usage")
    if not isinstance(usage,dict):
        raise ValueError("no usage object")
    return {"provider":"antigravity-cli", "model_id":model_id, "source":"official_headless_json",
            "num_turns":number(payload.get("num_turns")), "tokens":{k:number(usage.get(k)) for k in TOKEN_FIELDS}}

def import_transcript(path):
    """Local transcript format is version-dependent; select last USER_INPUT boundary only."""
    rows=[]
    with Path(path).open(encoding="utf-8") as f:
        for line in f:
            if not line.strip(): continue
            item=json.loads(line)
            if not isinstance(item,dict): raise ValueError("invalid transcript row")
            rows.append(item)
    boundaries=[i for i,x in enumerate(rows) if x.get("type")=="USER_INPUT"]
    if not boundaries: raise ValueError("no user turn")
    turns=[x for x in rows[boundaries[-1]+1:] if x.get("type")=="PLANNER_RESPONSE"]
    if not turns: raise ValueError("no model responses")
    indices=[x.get("step_index") for x in turns]
    if any(type(i) is not int for i in indices) or len(set(indices))!=len(indices):
        raise ValueError("missing or duplicate step indexes")
    models=sorted({x["model"] for x in turns if isinstance(x.get("model"),str)})
    tokens={}
    for field in TOKEN_FIELDS:
        vals=[number(x.get(field)) for x in turns]
        tokens[field]=sum(vals) if all(v is not None for v in vals) else None
    return {"provider":"antigravity-cli","model_ids":models,"source":"local_transcript_import",
            "scope":"last_user_turn_visible_responses","model_responses":len(turns),"tokens":tokens}

if __name__=="__main__":
    parser=argparse.ArgumentParser()
    parser.add_argument("transcript",type=Path)
    args=parser.parse_args()
    try: print(json.dumps(import_transcript(args.transcript),ensure_ascii=False,indent=2))
    except (OSError,ValueError,TypeError) as e:
        print(json.dumps({"status":"unavailable","reason":type(e).__name__}))
        sys.exit(2)
