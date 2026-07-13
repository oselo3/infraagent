# InfraAgent

**AI-Powered Monitoring and Automated Incident Response for Air-Gapped Distributed CBT Infrastructure**

InfraAgent is an autonomous, fully offline infrastructure monitoring and incident-response system built for Computer-Based Testing (CBT) environments where internet connectivity is unavailable or deliberately restricted during live examinations. It was designed and evaluated at the Ahmadu Bello University Distance Learning Centre (ABU DLC), which operates CBT infrastructure across 70+ examination locations serving 40,000–60,000 students per exam cycle with no prior automated monitoring.

InfraAgent detects infrastructure failures, classifies them using a locally hosted LLM, and automatically remediates low-risk incidents, while holding high-risk actions (like network issues) for explicit human approval, all without a single call to the internet.

This repository accompanies a Professional Master of Information Technology (MIT) project report. Full design rationale, literature review, testing methodology, and evaluation results are documented in the accompanying report; this README focuses on getting the system running.

---

## Architecture

InfraAgent is a five-layer, fully containerised pipeline:

1. **Data Collection** — Node Exporter (system metrics) + a custom CBT exporter (application-level health checks)
2. **Alert Routing** — Prometheus (metric evaluation) → Alertmanager (deduplication and routing)
3. **AI Reasoning** — a LangChain agent queries a locally hosted Mistral 7B model via Ollama to classify the alert and select a remediation playbook — no internet call is made at any point
4. **Remediation Execution** — Ansible playbooks execute low-risk fixes automatically; high-risk actions (network issues) are held for operator approval
5. **Notification** — a live `wall` broadcast alerts any operator with an open terminal session, plus a persistent audit log and a post-exam Telegram summary once connectivity returns

```
Node Exporter ──┐
                ├─► Prometheus ─► Alertmanager ─► LangChain Agent ─► Ollama (Mistral 7B)
CBT Exporter  ──┘                                          │
                                                           ▼
                                          ┌────────────────┴────────────────┐
                                          ▼                                 ▼
                                  Ansible (auto-remediate)          wall broadcast + agent-check
                                          │                                 │
                                          └──────────► Audit Log ◄──────────┘
```

### Failure modes covered

| ID | Failure | Detection | Response | Approval required |
|---|---|---|---|---|
| FM-01 | CBT application crash | Container/HTTP health check | Restart container | No |
| FM-02 | High CPU/RAM | Sustained threshold breach | Terminate rogue process | No |
| FM-03 | Network unreachability | Node Exporter unreachable | Flag for physical inspection | **Yes** |
| FM-04 | Application-level error | Application error metric | Capture logs, restart | No |

---

## Prerequisites

- Ubuntu 24.04 LTS (or similar) server
- Docker and Docker Compose
- [Ollama](https://ollama.com) with the `mistral` model pulled: `ollama pull mistral`
- SSH key pair for the agent to reach the host (see below)
- ~5GB RAM and ~15% CPU headroom (InfraAgent's measured footprint is ~545MB RAM / 1.2% CPU at idle)

---

## Setup

**1. Configure Ollama to be reachable from Docker containers:**

```bash
sudo mkdir -p /etc/systemd/system/ollama.service.d
sudo tee /etc/systemd/system/ollama.service.d/override.conf <<EOF
[Service]
Environment="OLLAMA_HOST=0.0.0.0:11434"
EOF
sudo systemctl daemon-reload
sudo systemctl restart ollama
```

**2. Generate an SSH key for Ansible and the agent's host access:**

```bash
ssh-keygen -t ed25519 -f ~/.ssh/infraagent_key -N ""
cat ~/.ssh/infraagent_key.pub >> ~/.ssh/authorized_keys
```

**3. Deploy the custom CBT exporter on the host:**

Edit `CBT_CONTAINER_NAME` in `cbt_exporter.py` to match your CBT application's container name, then:

```bash
sudo cp cbt-exporter.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now cbt-exporter
```

**4. Adjust the Docker gateway IP:**

`prometheus/prometheus.yml`, `agent/main.py`, and `cbt_exporter.py` reference `172.17.0.1` as the Docker bridge gateway. Confirm yours with:

```bash
docker network inspect bridge | grep Gateway
```

Update these files if your gateway IP differs.

**5. Adjust container names in the playbooks:**

`ansible/playbooks/restart_cbt_service.yml` and `restart_app_capture_log.yml` target a container named `cbt-web-1` — this is specific to the pilot deployment's CBT application. Replace it with your own CBT application's container name.

**6. Start the stack:**

```bash
mkdir -p logs
docker compose up -d --build
```

**7. Install the operator approval tool:**

```bash
sudo ln -sf "$(pwd)/infraagent-approve.sh" /usr/local/bin/agent-check
```

---

## Usage

```bash
# Check overall system status
curl -s http://localhost:8000/status | python3 -m json.tool

# View recent audit log entries
curl -s "http://localhost:8000/log?lines=20" | python3 -m json.tool

# When a wall broadcast tells you an approval is pending:
agent-check
```

---

## Known limitations / recommended follow-ups

- **FM-02 CPU threshold** was calibrated for an Intel Core Ultra 7 155U hybrid architecture (40% threshold). Different server hardware will likely need its own calibration — measure your peak CPU under `stress` and adjust `prometheus/alert_rules.yml` accordingly.
- **FM-04** currently relies on a placeholder `cbt_app_errors_total` metric in `cbt_exporter.py`. For production use, wire this into your CBT application's actual error/exception logging.
- **No unified dashboard yet.** Prometheus (`:9090`) and Alertmanager (`:9093`) each expose their own built-in web UIs, and `/status` / `/log` return JSON, but nothing currently consolidates these into a single operator-friendly view. A lightweight auto-refreshing dashboard is a natural next step for sites with an attached display.
- **Single-location pilot.** This was validated at one examination location; a phased multi-location rollout with per-site hardware calibration is the recommended path to scale.

---

## License

MIT License — see `LICENSE`.

## Acknowledgement

Developed as part of a Professional Master of Information Technology (MIT) project at Miva Open University. The system was piloted using infrastructure at the Ahmadu Bello University Distance Learning Centre (ABU DLC), where the author works as a Principal Systems Analyst.
