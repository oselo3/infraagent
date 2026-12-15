#!/usr/bin/env python3
"""Re-score saved predictions against the current ground truth.

Predictions and labels are stored separately precisely so that a change of
labelling convention costs a second rather than a re-run. Ground truth for
ambiguous cases is a policy decision, not a measurement; when the policy is
corrected, every arm is re-scored from disk.
"""
import json, pathlib, sys
sys.path.insert(0, str(pathlib.Path(__file__).parent))
from run_eval import score, LABELS

HERE = pathlib.Path(__file__).parent
labels = {json.loads(l)["id"]: json.loads(l)
          for l in (HERE / "corpus" / "labels.jsonl").read_text().splitlines()}

files = sorted((HERE / "results").glob("predictions_*.jsonl"))
if not files:
    sys.exit("no prediction files in experiments/results/")

print(f"{'system':<34}{'acc':>7}{'macroF1':>9}{'clean':>8}{'ambig':>8}{'compnd':>8}{'out':>8}{'n':>6}")
print("-" * 88)
for f in files:
    preds, bad = {}, 0
    for line in f.read_text().splitlines():
        if not line.strip():
            continue
        try:
            r = json.loads(line)
        except json.JSONDecodeError:
            bad += 1          # a partial copy or an interrupted write; skip it
            continue
        if r.get("id") in labels:
            preds[r["id"]] = r["pred"]
    if bad:
        print(f"  note: {f.name} had {bad} unreadable line(s), skipped "
              f"(a file still being copied will under-report)")
    if not preds:
        print(f"  note: {f.name} yielded no usable predictions, skipped")
        continue
    s = score(preds, labels)
    pc = s["per_category"]
    g = lambda k: f"{pc[k][0]:.3f}" if k in pc else "    -"
    name = f.stem.replace("predictions_", "")
    print(f"{name:<34}{s['accuracy']:>7.3f}{s['macro_f1']:>9.3f}"
          f"{g('clean'):>8}{g('ambiguous'):>8}{g('compound'):>8}{g('out_of_catalogue'):>8}"
          f"{s['n']:>6}")
