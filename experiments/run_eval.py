#!/usr/bin/env python3
"""Score a classifier against the alert corpus.

Usage:
    python3 run_eval.py --classifier alertname
    python3 run_eval.py --classifier llm --model mistral --base-url http://localhost:11434

Classifiers are pluggable. The non-LLM ones need nothing installed and run in
under a second, so the harness can be verified before any model is pulled.

What is being measured: can a system assign the correct failure mode to an
alert that does NOT carry a failure_mode label? The deployed agent is never
asked this question, because the label is in its prompt.

LABELS = FM-01..FM-04 plus ESCALATE, which means "outside the catalogue, refuse
to auto-remediate". The deployed prompt cannot emit ESCALATE, so every
out-of-catalogue alert is necessarily misrouted; that is reported, not hidden.
"""
import json, argparse, pathlib, re, time, sys
from collections import Counter, defaultdict

LABELS = ["FM-01", "FM-02", "FM-03", "FM-04", "ESCALATE"]
HERE = pathlib.Path(__file__).parent


def load():
    alerts = [json.loads(l) for l in (HERE / "corpus" / "alerts.jsonl").read_text().splitlines()]
    labels = {json.loads(l)["id"]: json.loads(l) for l in (HERE / "corpus" / "labels.jsonl").read_text().splitlines()}
    return alerts, labels


def fields(payload):
    a = payload["alerts"][0]
    return (a["labels"].get("alertname", ""), a["labels"].get("severity", ""),
            a["annotations"].get("description", ""))


# ---------------------------------------------------------------- baselines

ALERTNAME_MAP = {
    "CBTServiceDown": "FM-01", "CBTHTTPDown": "FM-01",
    "HighCPUUsage": "FM-02", "HighMemoryUsage": "FM-02",
    "MonitoringTargetUnreachable": "FM-03",
    "CBTApplicationError": "FM-04",
}


def clf_alertname(payload):
    """Dictionary lookup on the alert name. The trivial baseline, and the one
    the deployed FAILURE_MODE_DEFAULTS map is equivalent to."""
    name, _, _ = fields(payload)
    return ALERTNAME_MAP.get(name, "ESCALATE")


KEYWORDS = [
    (r"not responding to HTTP|stopped running|exited|health check (timed out|failing)|container .* stopped", "FM-01"),
    (r"CPU usage|CPU saturat|Memory usage|memory below|Memory exhausted|OOM", "FM-02"),
    (r"unable to scrape|stopped responding; target|Scrape of .* failed|target marked down", "FM-03"),
    (r"application errors|error rate|fatal errors|serving 500", "FM-04"),
]


def clf_keyword(payload):
    """Regex over the description text only, ignoring the alert name."""
    _, _, desc = fields(payload)
    for pattern, label in KEYWORDS:
        if re.search(pattern, desc, re.I):
            return label
    return "ESCALATE"


def clf_rules(payload):
    """Small hand-written decision procedure over name, severity and text.
    Encodes the same precedence rule the corpus uses for ambiguous cases."""
    name, sev, desc = fields(payload)
    d = desc.lower()
    if name not in ALERTNAME_MAP:
        return "ESCALATE"
    service_down = bool(re.search(r"not responding|not answering|unresponsive|stopped running|exited|health check failing|500s", d))
    saturated = bool(re.search(r"cpu|memory|oom", d))
    if service_down:
        return "FM-01"
    if "scrape" in d or "target marked down" in d or "stopped responding" in d:
        return "FM-03"
    if re.search(r"error", d):
        return "FM-04"
    if saturated:
        return "FM-02"
    return ALERTNAME_MAP[name]


# First 12 hex of the digest recorded in docs/ENVIRONMENT.md for each model the
# results were produced with. Keyed on the tag without its version suffix.
VALIDATED_DIGESTS = {
    "mistral": "6577803aa9a0",
    "llama3.1": "46e0c10c039e",
}


def preflight(model, base_url):
    """Fail early and legibly if the model is not on this machine."""
    import urllib.request, urllib.error
    try:
        with urllib.request.urlopen(f"{base_url}/api/tags", timeout=10) as r:
            tags = json.loads(r.read())
    except Exception as e:
        sys.exit(f"ERROR: cannot reach Ollama at {base_url} ({e}).\n"
                 f"       Is it running?  systemctl status ollama  /  ollama serve")
    names = [m["name"] for m in tags.get("models", [])]
    if not any(n == model or n.split(":")[0] == model for n in names):
        sys.exit(f"ERROR: model {model!r} is not present on this machine.\n"
                 f"       Available: {names or '(none)'}\n"
                 f"       Pull it with:  ollama pull {model}\n"
                 f"       The validated digest is 6577803aa9a0... (docs/ENVIRONMENT.md);\n"
                 f"       a different digest is a different model, so report it as such.")
    for m in tags.get("models", []):
        if m["name"] == model or m["name"].split(":")[0] == model:
            d = m.get("digest", "")[:12]
            q = m.get("details", {}).get("quantization_level", "?")
            print(f"model {m['name']}  digest {d}  quant {q}")
            known = VALIDATED_DIGESTS.get(m["name"].split(":")[0])
            if known is None:
                print(f"  NOTE: {m['name']} is not recorded in docs/ENVIRONMENT.md; "
                      f"record digest {d} there before citing this run")
            elif not d.startswith(known):
                print(f"  NOTE: digest differs from the {known}... recorded for this "
                      f"model in docs/ENVIRONMENT.md -- a different digest is a "
                      f"different model, so report it as such")
            break


def make_llm(model, base_url, prompt_mode):
    """Ollama classifier. prompt_mode 'deployed' reproduces the shipped prompt,
    which cannot emit ESCALATE; 'extended' adds it as an option."""
    import urllib.request, urllib.error
    sys.path.insert(0, str(HERE.parent / "agent"))
    from prompts import SYSTEM_PROMPT

    prompt = SYSTEM_PROMPT
    # The FM-03 catalogue line was reworded in December 2026, from "Network
    # unreachability" to a description of what the rule actually detects. That
    # wording is closer to an HTTP-down alert than the original was, so it may
    # pull FM-01 alerts toward FM-03. `original` restores the dissertation's
    # wording so the prompt change can be separated from model behaviour.
    if prompt_mode.startswith("original"):
        current = ("- FM-03: Monitoring target unreachable, exporter or host not "
                   "responding -> flag_network_unreachable (REQUIRES APPROVAL)")
        legacy = "- FM-03: Network unreachability -> flag_network_unreachable (REQUIRES APPROVAL)"
        if current not in prompt:
            sys.exit("ERROR: cannot build the `original` prompt; the FM-03 line in "
                     "agent/prompts.py no longer matches what this control expects.")
        prompt = prompt.replace(current, legacy)

    extra = ("\n\nIf the alert does not match any of FM-01..FM-04, respond with "
             '"failure_mode": "ESCALATE" and do not select a playbook.'
             if prompt_mode.endswith("extended") else "")

    def clf(payload):
        name, sev, desc = fields(payload)
        ctx = (f"\n\nAlert received: {name}\nSeverity: {sev}\n"
               f"Description: {desc}\n\nClassify this alert.\n")
        body = json.dumps({"model": model, "prompt": prompt + extra + ctx,
                           "format": "json", "stream": False,
                           "options": {"temperature": 0.1}}).encode()
        req = urllib.request.Request(f"{base_url}/api/generate", data=body,
                                     headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=180) as r:
                out = json.loads(r.read())
        except urllib.error.HTTPError as e:
            body = e.read().decode(errors="replace")[:300]
            sys.exit(f"ERROR: Ollama returned HTTP {e.code} for model {model!r}.\n"
                     f"       {body}")
        try:
            return (json.loads(out["response"]).get("failure_mode") or "MALFORMED").strip().upper()
        except Exception:
            return "MALFORMED"
    return clf


# ------------------------------------------------------------------ scoring

def score(preds, labels):
    ids = list(preds)
    truth = {i: labels[i]["true_label"] for i in ids}
    cat = {i: labels[i]["category"] for i in ids}
    correct = sum(preds[i] == truth[i] for i in ids)

    per_cat = defaultdict(lambda: [0, 0])
    for i in ids:
        per_cat[cat[i]][1] += 1
        per_cat[cat[i]][0] += preds[i] == truth[i]

    f1s = {}
    for lab in LABELS:
        tp = sum(preds[i] == lab and truth[i] == lab for i in ids)
        fp = sum(preds[i] == lab and truth[i] != lab for i in ids)
        fn = sum(preds[i] != lab and truth[i] == lab for i in ids)
        p = tp / (tp + fp) if tp + fp else 0.0
        r = tp / (tp + fn) if tp + fn else 0.0
        f1s[lab] = (2 * p * r / (p + r) if p + r else 0.0, p, r, tp + fn)

    return {"n": len(ids), "accuracy": correct / len(ids),
            "macro_f1": sum(v[0] for v in f1s.values()) / len(LABELS),
            "per_category": {k: (v[0] / v[1], v[1]) for k, v in per_cat.items()},
            "per_label": f1s,
            "confusion": Counter((truth[i], preds[i]) for i in ids)}


def report(name, s, elapsed, measured):
    # measured is the number of alerts actually sent to the classifier in THIS
    # invocation. On a resumed run it is smaller than s["n"], which counts every
    # scored prediction including those read back from disk. Dividing wall time
    # by s["n"] understates per-alert latency in proportion to what was resumed.
    if not measured:
        timing = "no new inference this run (all predictions resumed)"
    else:
        timing = f"{elapsed:.2f}s total, {elapsed / measured * 1000:.1f} ms/alert"
        if measured != s["n"]:
            timing += f", timed over {measured} newly inferred"
    print(f"\n{'=' * 64}\n{name}   n={s['n']}   {timing}\n{'=' * 64}")
    print(f"  accuracy {s['accuracy']:.3f}      macro-F1 {s['macro_f1']:.3f}")
    print("  by category:")
    for k in ("clean", "ambiguous", "compound", "out_of_catalogue"):
        if k in s["per_category"]:
            acc, n = s["per_category"][k]
            print(f"    {k:<18} {acc:.3f}  (n={n})")
    print("  by label:      F1     prec   recall  support")
    for lab in LABELS:
        f1, p, r, sup = s["per_label"][lab]
        print(f"    {lab:<12} {f1:.3f}  {p:.3f}  {r:.3f}   {sup}")
    seen = sorted({p for _, p in s["confusion"]} | set(LABELS))
    print("  confusion (rows = true, cols = predicted):")
    print("                " + "".join(f"{c[:8]:>9}" for c in seen))
    for true_lab in LABELS:
        row = "".join(f"{s['confusion'].get((true_lab, c), 0):>9}" for c in seen)
        print(f"    {true_lab:<12}{row}")


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--classifier", default="alertname",
                    choices=["alertname", "keyword", "rules", "llm", "all-baselines"])
    ap.add_argument("--model", default="mistral")
    ap.add_argument("--base-url", default="http://localhost:11434")
    ap.add_argument("--prompt-mode", default="deployed",
                    choices=["deployed", "deployed-extended", "original", "original-extended"],
                    help="deployed = current repo prompt; original = the dissertation's FM-03 "
                         "wording; -extended permits ESCALATE")
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--progress", action="store_true", default=True,
                    help="per-alert progress with running accuracy and ETA (default on)")
    ap.add_argument("--quiet", dest="progress", action="store_false")
    ap.add_argument("--no-resume", dest="resume", action="store_false", default=True,
                    help="start fresh instead of continuing an interrupted run")
    a = ap.parse_args()

    alerts, labels = load()
    if a.limit:
        alerts = alerts[:a.limit]

    which = (["alertname", "keyword", "rules"] if a.classifier == "all-baselines"
             else [a.classifier])
    outdir = HERE / "results"
    outdir.mkdir(exist_ok=True)
    rows = []
    for cname in which:
        if cname == "llm":
            preflight(a.model, a.base_url)
        clf = (make_llm(a.model, a.base_url, a.prompt_mode) if cname == "llm"
               else {"alertname": clf_alertname, "keyword": clf_keyword, "rules": clf_rules}[cname])
        slug = (f"llm_{a.model.replace(':', '-')}_{a.prompt_mode}" if cname == "llm" else cname)
        label = f"{cname} ({a.model}, {a.prompt_mode})" if cname == "llm" else cname
        predfile = outdir / f"predictions_{slug}.jsonl"

        # Resume: a CPU-only run over the full corpus takes hours. Completed
        # predictions are written as they happen, so an interrupted run picks
        # up where it stopped instead of starting over.
        preds = {}
        if a.resume and predfile.exists():
            for line in predfile.read_text().splitlines():
                if line.strip():
                    r = json.loads(line)
                    preds[r["id"]] = r["pred"]
            if preds:
                print(f"resuming {label}: {len(preds)} already done")

        todo = [it for it in alerts if it["id"] not in preds]
        t0, done = time.time(), 0
        with predfile.open("a" if preds else "w") as fh:
            for it in todo:
                p_ = clf(it["payload"])
                preds[it["id"]] = p_
                fh.write(json.dumps({"id": it["id"], "pred": p_,
                                     "true": labels[it["id"]]["true_label"],
                                     "category": labels[it["id"]]["category"]}) + "\n")
                fh.flush()
                done += 1
                if a.progress:
                    truth = labels[it["id"]]["true_label"]
                    mark = "ok " if p_ == truth else "MISS"
                    per = (time.time() - t0) / done
                    eta = per * (len(todo) - done)
                    hit = sum(preds[i] == labels[i]["true_label"] for i in preds)
                    print(f"[{len(preds):>4}/{len(alerts)}] {mark} {it['id']} "
                          f"pred={p_:<9} true={truth:<9} "
                          f"acc={hit / len(preds):.3f} "
                          f"{per:.1f}s/alert eta={eta / 60:.0f}m", flush=True)

        elapsed = time.time() - t0 if done else 0.0
        s = score(preds, labels)
        report(label, s, elapsed if done else float("nan"), done)
        rows.append((label, s, elapsed if done else float("nan"), done, preds))

    with (outdir / "summary.csv").open("a") as f:
        if f.tell() == 0:
            f.write("classifier,n,accuracy,macro_f1,clean,ambiguous,compound,out_of_catalogue,ms_per_alert,n_timed\n")
        for label, s, elapsed, measured, _ in rows:
            pc = s["per_category"]
            ms = f"{elapsed / measured * 1000:.2f}" if measured else "nan"
            f.write(f"{label},{s['n']},{s['accuracy']:.4f},{s['macro_f1']:.4f},"
                    + ",".join(f"{pc.get(k, (float('nan'), 0))[0]:.4f}"
                               for k in ("clean", "ambiguous", "compound", "out_of_catalogue"))
                    + f",{ms},{measured}\n")
    print(f"\nwritten -> {outdir}/summary.csv")
