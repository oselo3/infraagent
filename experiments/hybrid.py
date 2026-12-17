#!/usr/bin/env python3
"""Score a deterministic router that consults the model only where it helps.

Policy, in order:
  1. Alert name not in the catalogue      -> ESCALATE, never auto-remediate.
  2. Description carries BOTH a saturation cue and a service-down cue
     (the ambiguous shape)                -> defer to the model's answer.
  3. Otherwise                            -> route on the alert rule's own name.

The ambiguity test keys on a TEXTUAL property of the alert -- two different
kinds of signal in one description -- not on the label. It could be computed at
runtime with no ground truth available, which is what makes it a router rather
than an oracle. It is still a heuristic written by the same author as the
corpus, so read it as a design evaluation, not an independent measurement.

Uses the saved model predictions; no inference is run.
"""
import json, pathlib, re, sys
sys.path.insert(0, str(pathlib.Path(__file__).parent))
from run_eval import score, ALERTNAME_MAP, fields

HERE = pathlib.Path(__file__).parent
SATURATION = r"cpu|memory|oom|saturat"
SERVICE_DOWN = r"not responding|not answering|unresponsive|health check failing|stopped running|serving 500"

alerts = {json.loads(l)["id"]: json.loads(l)["payload"]
          for l in (HERE / "corpus" / "alerts.jsonl").read_text().splitlines()}
labels = {json.loads(l)["id"]: json.loads(l)
          for l in (HERE / "corpus" / "labels.jsonl").read_text().splitlines()}


def load(name):
    out = {}
    f = HERE / "results" / f"predictions_{name}.jsonl"
    for line in f.read_text().splitlines():
        if line.strip():
            try:
                r = json.loads(line)
            except json.JSONDecodeError:
                continue
            out[r["id"]] = r["pred"]
    return out


def hybrid(llm_preds):
    preds, deferred = {}, 0
    for aid, payload in alerts.items():
        name, _, desc = fields(payload)
        if name not in ALERTNAME_MAP:
            preds[aid] = "ESCALATE"
        elif re.search(SATURATION, desc, re.I) and re.search(SERVICE_DOWN, desc, re.I):
            preds[aid] = llm_preds.get(aid, ALERTNAME_MAP[name])
            deferred += 1
        else:
            preds[aid] = ALERTNAME_MAP[name]
    return preds, deferred


ARMS = sys.argv[1:] or ["llm_mistral_deployed-extended",
                        "llm_mistral_deployed",
                        "llm_llama3.1-8b_deployed"]

for arm in ARMS:
    llm = load(arm)
    preds, deferred = hybrid(llm)
    s = score(preds, labels)
    pc = s["per_category"]
    print(f"\nrouter + {arm}")
    print(f"  deferred to the model: {deferred} of {len(alerts)} alerts "
          f"({deferred / len(alerts) * 100:.0f}%)")
    print(f"  accuracy {s['accuracy']:.3f}   macro-F1 {s['macro_f1']:.3f}")
    for k in ("clean", "ambiguous", "compound", "out_of_catalogue"):
        if k in pc:
            print(f"    {k:<18} {pc[k][0]:.3f}  (n={pc[k][1]})")
    wrong = [(i, preds[i], labels[i]["true_label"], labels[i]["category"])
             for i in preds if preds[i] != labels[i]["true_label"]]
    print(f"  remaining errors: {len(wrong)}")
    for w in wrong[:6]:
        print(f"    {w[0]} pred={w[1]:<9} true={w[2]:<9} {w[3]}")
