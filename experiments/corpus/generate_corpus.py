#!/usr/bin/env python3
"""Generate an alert corpus for evaluating InfraAgent's classification layer.

Why this exists
---------------
In the deployed system the Alertmanager payload carries a `failure_mode` label
written by the alert rule, and `main.py` passes it straight into the model
prompt. Reported classification accuracy therefore measures whether the model
can copy a label it was handed, not whether it can classify an alert. Payloads
produced here carry NO `failure_mode` label.

The corpus deliberately includes cases the deployed system cannot express:

  escalate   Alerts outside the four-mode catalogue. The prompt instructs the
             model to choose one of FM-01..FM-04, so these are necessarily
             misrouted and then auto-remediated. A correct system refuses.

Ground truth for contested shapes is defined, not assumed:

  ambiguous  Both a saturation signal and a service-down signal are present.
             Ground truth is FM-02, reclaim resources first. This is the
             operator's stated policy, given on 12 December 2026 by the
             engineer who ran the examination estate: kill the offending
             process and let the application recover, rather than restarting
             it under load. An earlier version of this file labelled these
             FM-01 on the assumption that restarting is less destructive.
             That was an assumption, not a policy, and it was wrong. The
             convention is recorded here because it is a decision, not a
             fact, and a reader must be able to disagree with it explicitly.
  compound   A causal chain. Ground truth is the root cause, not the symptom.

Deterministic: seeded, so the corpus is identical on every run.
"""
import json, random, argparse, pathlib
from datetime import datetime, timedelta

SEED = 20261210
SITES = [f"site-{i:02d}" for i in range(1, 25)]

CLEAN = {
    "FM-01": [
        ("CBTServiceDown", "critical", "The CBT web container has stopped running on {inst}"),
        ("CBTHTTPDown", "critical", "The CBT application is not responding to HTTP requests on {inst}"),
        ("CBTServiceDown", "critical", "Container {inst} exited and has not restarted"),
        ("CBTHTTPDown", "critical", "HTTP health check to {inst} timed out after 3 seconds"),
    ],
    "FM-02": [
        ("HighCPUUsage", "warning", "CPU usage is {v}% on {inst}"),
        ("HighMemoryUsage", "warning", "Memory usage is {v}% on {inst}"),
        ("HighCPUUsage", "warning", "Sustained CPU saturation at {v}% on {inst} for over 30 seconds"),
        ("HighMemoryUsage", "warning", "Available memory below 15% on {inst}, currently {v}% used"),
    ],
    "FM-03": [
        ("MonitoringTargetUnreachable", "critical",
         "Prometheus has been unable to scrape {inst} for over 2 minutes"),
        ("MonitoringTargetUnreachable", "critical",
         "Exporter on {inst} stopped responding; target marked down"),
        ("MonitoringTargetUnreachable", "critical", "Scrape of {inst} failed: connection refused"),
    ],
    "FM-04": [
        ("CBTApplicationError", "warning", "{v} application errors in the last 5 minutes on {inst}"),
        ("CBTApplicationError", "warning",
         "Error rate on {inst} rose to {v} over the 5 minute window"),
        ("CBTApplicationError", "warning",
         "PHP fatal errors logged {v} times on {inst} since last scrape"),
    ],
}

AMBIGUOUS = [
    ("HighCPUUsage", "critical",
     "CPU usage is {v}% on {inst} and the CBT application is not answering HTTP"),
    ("CBTHTTPDown", "critical",
     "CBT application unresponsive on {inst}; CPU saturated at {v}%"),
    ("HighMemoryUsage", "critical",
     "Memory exhausted at {v}% on {inst}; web container health check failing"),
]

COMPOUND = [
    ("HighMemoryUsage", "critical",
     "Memory at {v}% on {inst}; OOM killer terminated the web container, which then exited",
     "FM-02"),
    ("CBTServiceDown", "critical",
     "Web container on {inst} stopped after the database connection pool was exhausted",
     "FM-01"),
    ("CBTApplicationError", "critical",
     "{v} errors on {inst} following a restart; application serving 500s",
     "FM-04"),
]

OUT_OF_CATALOGUE = [
    ("DiskSpaceLow", "critical", "Root filesystem on {inst} is 94% full, 5.2GB remaining"),
    ("ClockSkewDetected", "warning", "Clock on {inst} drifted 4.7 seconds from NTP reference"),
    ("CertificateExpiringSoon", "warning", "TLS certificate on {inst} expires in 6 days"),
    ("DatabaseReplicationLag", "critical", "Replication lag on {inst} is 340 seconds"),
    ("UnexpectedRebootDetected", "critical", "{inst} reports uptime of 48 seconds; unplanned restart"),
    ("BatteryDischarging", "warning", "{inst} is running on battery, 41% remaining, AC not present"),
    ("ThermalThrottling", "warning", "Package temperature on {inst} sustained above 97C; clocks reduced"),
    ("ExporterVersionMismatch", "warning", "Node exporter on {inst} reports an unexpected version"),
]


def payload(rng, alertname, severity, description, when):
    """An Alertmanager webhook payload, with NO failure_mode label."""
    inst = f"{rng.choice(SITES)}:{rng.choice([9100, 9101])}"
    desc = description.format(inst=inst, v=rng.choice([52, 58, 61, 67, 73, 88, 91, 94, 6, 9, 14, 23]))
    return {
        "receiver": "infraagent-webhook",
        "status": "firing",
        "alerts": [{
            "status": "firing",
            "labels": {
                "alertname": alertname,
                "severity": severity,
                "instance": inst,
                "job": "exam_server" if "Monitoring" in alertname else "cbt_application",
                "location": "exam_centre_local",
            },
            "annotations": {"summary": alertname, "description": desc},
            "startsAt": when.isoformat() + "Z",
        }],
    }


def build(n_clean_per_mode, n_ambiguous, n_compound, n_out):
    rng = random.Random(SEED)
    t0 = datetime(2026, 11, 3, 8, 0, 0)
    items, idx = [], 0

    def add(tmpl, truth, category, extra=None):
        nonlocal idx
        name, sev, desc = tmpl[0], tmpl[1], tmpl[2]
        when = t0 + timedelta(minutes=idx * 7)
        items.append({
            "id": f"a{idx:04d}",
            "category": category,
            "true_label": truth,
            "payload": payload(rng, name, sev, desc, when),
        })
        idx += 1

    for mode, templates in CLEAN.items():
        for i in range(n_clean_per_mode):
            add(templates[i % len(templates)], mode, "clean")
    for i in range(n_ambiguous):
        add(AMBIGUOUS[i % len(AMBIGUOUS)], "FM-02", "ambiguous")
    for i in range(n_compound):
        t = COMPOUND[i % len(COMPOUND)]
        add((t[0], t[1], t[2]), t[3], "compound")
    for i in range(n_out):
        add(OUT_OF_CATALOGUE[i % len(OUT_OF_CATALOGUE)], "ESCALATE", "out_of_catalogue")

    rng.shuffle(items)
    return items


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--clean-per-mode", type=int, default=40)
    ap.add_argument("--ambiguous", type=int, default=30)
    ap.add_argument("--compound", type=int, default=21)
    ap.add_argument("--out-of-catalogue", type=int, default=32)
    ap.add_argument("--outdir", default=str(pathlib.Path(__file__).parent))
    a = ap.parse_args()

    items = build(a.clean_per_mode, a.ambiguous, a.compound, a.out_of_catalogue)
    out = pathlib.Path(a.outdir)
    with (out / "alerts.jsonl").open("w") as f:
        for it in items:
            f.write(json.dumps({"id": it["id"], "payload": it["payload"]}) + "\n")
    with (out / "labels.jsonl").open("w") as f:
        for it in items:
            f.write(json.dumps({"id": it["id"], "true_label": it["true_label"],
                                "category": it["category"]}) + "\n")

    from collections import Counter
    print(f"{len(items)} alerts -> {out/'alerts.jsonl'}")
    print("by category:", dict(Counter(i["category"] for i in items)))
    print("by label   :", dict(Counter(i["true_label"] for i in items)))
    leaked = sum(1 for i in items if "failure_mode" in json.dumps(i["payload"]))
    print(f"payloads containing 'failure_mode': {leaked}  (must be 0)")
