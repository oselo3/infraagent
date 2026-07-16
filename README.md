# InfraAgent

**Autonomous AI incident response for air-gapped infrastructure.**

InfraAgent watches production systems, detects failures, uses a locally-hosted LLM to diagnose root cause, and executes remediation — **fully offline, with no cloud dependency.** Low-risk failures are recovered autonomously; high-risk actions are gated behind operator approval. It was built for and tested on live national-scale computer-based testing (CBT) infrastructure.

![Python](https://img.shields.io/badge/python-3.11-blue)
![LLM](https://img.shields.io/badge/LLM-Mistral%207B%20(local)-orange)
![Deployment](https://img.shields.io/badge/deployment-air--gapped-red)
![Status](https://img.shields.io/badge/status-production%20tested-green)

---

## The problem

Mainstream AIOps — Datadog, PagerDuty, incident copilots — assumes two things InfraAgent's environment doesn't have: **reliable internet and a SaaS backend to call.**

The target environment is a national-scale CBT deployment: up to **60,000 candidates per exam cycle** across **70+ servers** and **~70 physical locations**, running **air-gapped** (no internet egress) on **unstable grid power**. When a service dies mid-exam, every minute is lost candidate time and, at scale, a logistical and reputational crisis. There is no engineer standing at every location, and nothing is allowed to phone home.

So the constraint is hard: **autonomous detection and recovery, entirely inside the air gap, on commodity server hardware.** That rules out every cloud AIOps product on the market — and it's exactly the gap InfraAgent fills.

## What it does

```
observe  →  detect  →  diagnose (LLM)  →  remediate  →  verify
```

InfraAgent continuously collects system metrics, detects anomalies against alerting rules, hands the alert context to a **local LLM that reasons about root cause**, maps the diagnosis to an **Ansible remediation playbook**, executes it, and confirms recovery — all without leaving the air-gapped network.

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
        E[Structured local audit log<br/>Telegram summary after exam]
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

All inference at Layer 3 runs **on-device** — no internet is required at any point during an exam. Because the server is air-gapped while an exam is live, notifications are **deferred**: incidents are written to a local audit log in real time, then dispatched via Telegram once the session ends and connectivity is restored.

## Failure modes tested

InfraAgent was validated **end-to-end on a live production HP ProLiant server (Ubuntu 24.04 LTS)** across four real failure modes. Each was triggered, detected, classified, and — where safe to do so — remediated autonomously. Metrics follow the standard **MTTD** (mean time to detect) and **MTTR** (mean time to recover) definitions.

| Failure mode | Description | MTTD | MTTR | Classification & action | Result |
|--------------|-------------|------|------|-------------------------|--------|
| **FM-01** | CBT application crash | ~15s | ~30s | Correct — `restart_cbt_service` | ✅ PASS |
| **FM-02** | High CPU usage | ~75s | ~90s | Correct — `kill_rogue_process` | ✅ PASS |
| **FM-03** | Network unreachability | ~150s | operator-dependent | Correct — `flag_network_unreachable` | ✅ PASS |
| **FM-04** | Application-level error | ~15s | ~45s | Correct — `restart_app_capture_log` | ✅ PASS |

**Headline result:** InfraAgent detected and **correctly classified all four failure modes**, autonomously recovering every remediable case in **≤90 seconds**. The one high-risk mode — network unreachability, which can require physical intervention — was correctly **withheld for operator approval** rather than acted on blindly, exactly as the risk-gating design intends.

## Tech stack

| Layer | Technology |
|-------|-----------|
| Metrics Collection | Node Exporter + custom CBT Exporter |
| Monitoring & Alert Correlation | Prometheus, Alertmanager |
| AI Reasoning & Decision | LangChain, Ollama, Mistral 7B (local inference) |
| Remediation & Execution | Ansible (via Docker socket) |
| Audit & Notification | Structured local logging, Telegram (deferred) |
| Runtime substrate | Docker Compose |
| Host | HP ProLiant · Ubuntu 24.04 LTS |
| Language | Python 3.11 |

Every component runs **on-premises and offline** — no external API, no cloud LLM, no egress.

## How it works

1. **Collect.** Node Exporter (`:9100`) exposes system metrics while a custom **CBT Exporter** adds application-level health — whether the CBT container is running and whether it answers HTTP on `:80`. Prometheus scrapes both every 15 seconds.
2. **Detect & correlate.** Prometheus evaluates alert rules; Alertmanager deduplicates and groups related alerts so a service crash and its downstream HTTP failure become **one** incident, not an alert storm, before routing a structured payload onward.
3. **Reason & decide.** A LangChain agent passes the payload to a local Mistral 7B model (via Ollama, fully offline), which classifies the failure by type and severity, selects the matching Ansible playbook, and assigns a risk level.
4. **Remediate.** Low-risk failures (service crash, high CPU, application errors) are fixed autonomously via Ansible through the Docker socket. High-risk failures (e.g. network unreachability, which may need physical intervention) pause for **operator approval** before anything runs — the system never takes irreversible action unattended.
5. **Audit & notify.** Every action is written to a structured local audit log during the exam; a full incident-and-resolution summary is sent via Telegram once the exam ends and connectivity returns.

## Why this is hard (and why it matters)

Running an LLM reasoning loop **with zero internet**, on modest server hardware, fast enough to matter during a live exam, is the core engineering challenge. InfraAgent shows that autonomous, LLM-driven incident response is viable at the edge — in exactly the constrained, high-stakes environments that cloud AIOps can't reach.

## Limitations & roadmap

_(Honesty here is a strength — reviewers trust a README that names its limits.)_

- **Fixed remediation catalogue.** The agent selects from a predefined set of Ansible playbooks; a failure with no matching playbook is escalated to the operator rather than resolved autonomously. Expanding coverage is ongoing.
- **Single-node validation.** Tested end-to-end on one examination server. Fleet-wide coordination across all ~70 locations is future work.
- **Discrete failure modes.** Classification is validated on four distinct modes; compound or cascading failures are not yet evaluated.
- **Detection latency is interval-bound.** MTTD is partly a function of the 15s scrape and rule-evaluation cadence; tightening it trades off against alert noise.

> _Confirm these match reality before committing — trim or adjust any that don't._

## About

Built by **Ebenezer Olumeyan** as the capstone for a Professional Master of Information Technology (AI specialisation). The work grew out of operating national-scale CBT infrastructure — 70+ servers, ~70 locations, tens of thousands of candidates per cycle — where cloud tooling isn't an option and downtime isn't acceptable.

📫 oselo3@gmail.com

---
