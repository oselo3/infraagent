# InfraAgent

**Autonomous AI incident response for air-gapped infrastructure.**

InfraAgent watches production systems, detects failures, uses a locally-hosted LLM to diagnose the root cause, and executes remediation — **fully offline, with no cloud dependency.** Low-risk failures are recovered autonomously; high-risk actions are gated behind operator approval. It was built for and tested on live national-scale computer-based testing (CBT) infrastructure.

![Python](https://img.shields.io/badge/python-3.11-blue)
![LLM](https://img.shields.io/badge/LLM-Mistral%207B%20(local)-orange)
![Deployment](https://img.shields.io/badge/deployment-air--gapped-red)
![Status](https://img.shields.io/badge/status-production%20tested-green)

---

## The problem

Mainstream AIOps — Datadog, PagerDuty, incident copilots — assumes two things InfraAgent's environment doesn't have: **reliable internet and a SaaS backend to call.**

The target environment is a national-scale CBT deployment: up to **60,000 candidates per exam cycle** across **70+ servers** and **~70 physical locations**, running **air-gapped** (no internet egress) on **unstable grid power**. When a service dies mid-exam, every minute is lost candidate time and, at scale, a logistical and reputational crisis. There is no engineer standing at every location, and nothing is allowed to phone home.

So the constraint is hard: **autonomous detection and recovery, entirely inside the air gap, on the commodity laptops that serve as examination-centre servers.** That rules out every cloud AIOps product on the market — and it's exactly the gap InfraAgent fills.

## What it does

```
observe  →  detect  →  diagnose (LLM)  →  remediate  →  verify
```

InfraAgent continuously collects system metrics, detects anomalies against alerting rules, hands the alert context to a **local LLM that reasons about the root cause**, maps the diagnosis to an **Ansible remediation playbook**, executes it, and confirms recovery — all without leaving the air-gapped network.

## Architecture

A five-layer edge AIOps pipeline. Telemetry flows up; decisions and actions flow down.

```mermaid
flowchart TD
    subgraph L1["Layer 1 · Metrics Collection"]
        A[Node Exporter :9100<br/>CPU · RAM · disk I/O · network · processes]
        A2[CBT Exporter<br/>cbt_container_running · cbt_http_up :80]
    end
    subgraph L2["Layer 2 · Monitoring &amp; Alert Correlation"]
        B[Prometheus<br/>scrape every 15s · evaluate alert rules]
        B2[Alertmanager<br/>deduplicate · group · route]
    end
    subgraph L3["Layer 3 · AI Reasoning &amp; Decision"]
        C[LangChain agent + Ollama / Mistral 7B<br/>classify failure &amp; severity · select playbook · risk-gate]
    end
    subgraph L4["Layer 4 · Remediation &amp; Execution"]
        D1[Low-risk → autonomous]
        D2[High-risk → operator approval]
        D[Ansible via Docker socket]
    end
    subgraph L5["Layer 5 · Audit &amp; Notification"]
        E[Structured local audit log<br/>append-only, on-device]
    end

    A --> B
    A2 --> B
    B --> B2
    B2 -->|structured alert payload| C
    C -->|low risk| D1
    C -->|high risk| D2
    D1 --> D
    D2 -->|on approval| D
    D -->|apply fix| F[(Examination server)]
    F -->|metrics confirm recovery| A
    C --> E
    D --> E

    style C fill:#f97316,stroke:#c2410c,color:#fff
```

All inference at Layer 3 runs **on-device** — no internet is required at any point during an exam. Because the server is air-gapped while an exam is live, incidents are written to a local append-only audit log in real time. Off-box delivery of a post-exam summary is designed but **not implemented** (see Limitations).

## Failure modes tested

InfraAgent was validated **end-to-end on a live production examination server (Intel Core Ultra 7 155U, Ubuntu 24.04 LTS)** across four real failure modes. Each was triggered, detected, classified, and — where safe to do so — remediated autonomously. Metrics follow the standard **MTTD** (mean time to detect) and **MTTR** (mean time to recover) definitions.

| Failure mode | Description | MTTD | MTTR | Classification & action | Result |
|--------------|-------------|------|------|-------------------------|--------|
| **FM-01** | CBT application crash | ~45s | ~30s | Correct — `restart_cbt_service` | ✅ PASS |
| **FM-02** | High CPU usage | ~75s | not yet measured | Correct — `kill_rogue_process` | ✅ remediation verified 2026-12-10 (manual trigger) |
| **FM-03** | Monitoring target unreachable | ~150s | operator-dependent | Correct — `flag_network_unreachable` | ✅ PASS |
| **FM-04** | Application-level error | ~15s | ~45s | Correct — `restart_app_capture_log` | ⚠️ VIA INJECTED ALERT — see Limitations |

**Headline result:** InfraAgent detected and routed all four failure modes to the correct playbook, autonomously recovering FM-01 in **≤30 seconds** from alert receipt. See Limitations for what this does and does not establish. The one high-risk mode — network unreachability, which can require physical intervention — was correctly **withheld for operator approval** rather than acted on blindly, exactly as the risk-gating design intends.

## Tech stack

| Layer | Technology |
|-------|-----------|
| Metrics Collection | Node Exporter + custom CBT Exporter |
| Monitoring & Alert Correlation | Prometheus, Alertmanager |
| Routing & Tiebreaking | Deterministic router; LangChain, Ollama, Mistral 7B (local) on ambiguous alerts only |
| Remediation & Execution | Ansible (via Docker socket) |
| Audit & Notification | Structured local logging (on-device) |
| Runtime substrate | Docker Compose |
| Host | HP ProBook 440 G11 · Intel Core Ultra 7 155U · Ubuntu 24.04 LTS |
| Language | Python 3.11 |

Every component runs **on-premises and offline** — no external API, no cloud LLM, no egress.

The exact validated environment — hardware, container digests, model digest and quantisation, and the co-resident workload the measurements include — is recorded in [`docs/ENVIRONMENT.md`](docs/ENVIRONMENT.md).

## How it works

1. **Collect.** Node Exporter (`:9100`) exposes system metrics while a custom **CBT Exporter** adds application-level health — whether the CBT container is running and whether it answers HTTP on `:80`. Prometheus scrapes both every 15 seconds.
2. **Detect & correlate.** Prometheus evaluates alert rules; Alertmanager deduplicates and groups related alerts so a service crash and its downstream HTTP failure become **one** incident, not an alert storm, before routing a structured payload onward.
3. **Route.** The alert rule names the condition it detects and writes it as a `failure_mode` label, so the agent routes on that label rather than asking a model to re-derive it. An alert whose mode is not in the catalogue is escalated to an operator and never auto-remediated. The one exception is an alert whose description carries both a saturation and a service-down signal, where the label cannot express the answer: there the agent consults the local Mistral 7B model via Ollama, and accepts its reply only if it names one of the two candidate modes. Measured over 243 unlabelled alerts, this routes correctly on 0.988 under ideal ambiguity detection, against 0.959 for the lookup alone and 0.823 for the model alone, while invoking the model on 12% of alerts (`experiments/`).
4. **Remediate.** Low-risk failures (service crash, high CPU, application errors) are fixed autonomously via Ansible through the Docker socket. High-risk failures (e.g. a monitoring target that stops responding, which may need physical intervention) pause for **operator approval** before anything runs — the system never takes irreversible action unattended.
5. **Audit.** Every action is written to a structured, append-only local audit log during the exam. Post-exam off-box summary delivery is designed but not implemented.

## Why this is hard (and why it matters)

Running an LLM reasoning loop **with zero internet**, on mobile-class CPU hardware chosen for portability rather than throughput, fast enough to matter during a live exam, is the core engineering challenge. InfraAgent shows that autonomous, LLM-driven incident response is viable at the edge, in exactly the constrained, high-stakes environments that cloud AIOps can't reach.

## Limitations & roadmap

- **Fixed remediation catalogue.** The agent selects from a predefined set of Ansible playbooks; a failure with no matching playbook is escalated to the operator rather than resolved autonomously. Expanding coverage is ongoing.
- **Single-node validation.** Tested end-to-end on one examination server. Fleet-wide coordination across all ~70 locations is future work.
- **Discrete failure modes.** Classification is validated on four distinct modes; compound or cascading failures are not yet evaluated.
- **Detection latency is interval-bound.** MTTD is partly a function of the 15s scrape and rule-evaluation cadence; tightening it trades off against alert noise.
- **FM-02 remediation was a silent no-op until 2026-12-10, and its end-to-end latency is still unmeasured.** In the original test runs the playbook terminated nothing: the agent image ships without `procps` and the container has its own PID namespace, so the process lookup returned empty, the conditional kill was skipped, and the play still exited 0 — which the agent recorded as `SUCCESS`. The defect was invisible precisely because the system reported on its own actions rather than their effects. The playbook was rewritten in December 2026 to run unprivileged on the host, sample CPU as a `/proc` delta rather than a lifetime average, terminate the target's whole process group behind a protected-process guard, and re-sample afterwards to confirm the condition cleared — failing loudly at every step where it previously succeeded quietly. Remediation is verified against a detached `stress` process group; **alert-triggered MTTR has not yet been measured**, and the original reported FM-02 results should be read as detection-and-classification only.
- **FM-04 was exercised by injected alert.** The `cbt_app_errors_total` metric is a hardcoded placeholder not yet wired to the application's error log, so the FM-04 alert cannot fire from real application errors. The reported result comes from a hand-constructed payload POSTed to the agent's `/alert` endpoint.
- **The model is a poor classifier and no longer does the routing.** *(Addressed December 2026; the router below is implemented and integration-tested.)* The alert payload carries a `failure_mode` label that the agent passes into the model prompt, so any agreement it reports measures copying, not classifying. Measured properly on 243 alerts with the label stripped (`experiments/`), Mistral 7B scores 0.745–0.823 depending on prompt, while a dictionary lookup on the alert name scores 0.959 at zero latency. The model does win where judgement is required — 0.900 against 0.667 on alerts carrying both a saturation and a service-down signal — so the indicated design is a deterministic router that consults the model only on those, not the current one that asks it to classify everything.
- **The agent could not decline to act.** *(Addressed December 2026: the catalogue is closed and an unrecognised alert escalates without action.)* The prompt requires one of FM-01..FM-04, so alerts outside the catalogue are assigned a playbook anyway. Of 32 such alerts, 22 were routed to an auto-executing remediation under the deployed prompt, and the model twice invented a failure mode that does not exist. Permitting an explicit refusal removes the invented category and recovers 12 of 32; refusals are never wrong when they occur, but occur in a minority of the cases that warrant them.
- **Off-box notification is not implemented.** Post-exam delivery of an incident summary is part of the design but no such code exists in this repository.

## About

Built by **Ebenezer Olumeyan** as the capstone for a Professional Master of Information Technology (AI specialisation). The work grew out of operating a national-scale CBT infrastructure, 70+ servers, ~70 locations, tens of thousands of candidates per cycle, where cloud tooling isn't an option and downtime isn't acceptable.

📫 oselo3@gmail.com

---
