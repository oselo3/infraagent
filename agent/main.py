import asyncio
import json
import os
import uuid
from fastapi import FastAPI, HTTPException
from pydantic import BaseModel
from langchain_ollama import OllamaLLM
from tools import (run_playbook, write_audit_log, read_audit_log,
                   check_recurring_failure, notify_operator, route_alert,
                   parse_pending, describe_failure)
from prompts import SYSTEM_PROMPT

app = FastAPI(title="InfraAgent", version="1.0.0")

# Name of the CBT application container this agent watches. Override per
# deployment: CBT_CONTAINER=<your container name> in the environment.
CBT_CONTAINER = os.environ.get("CBT_CONTAINER", "cbt-web-1")

# How long to wait for an operator before proceeding unattended. During an
# examination an unanswered prompt usually means nobody is watching, not that
# nobody has decided, and a stalled agent helps no one. Set to 0 to wait
# indefinitely, which is the pre-December behaviour.
APPROVAL_TIMEOUT = int(os.environ.get("INFRAAGENT_APPROVAL_TIMEOUT", "300"))

# Off by default. The model adds 20-35s per alert, and its only remaining use
# here is prose for the audit log, which must never delay or affect an action.
NARRATE = os.environ.get("INFRAAGENT_NARRATE", "0") == "1"

PENDING = "/logs/pending_approval.txt"

# Local, offline LLM inference — no internet call is ever made.
#
# The host address depends on the Docker network this container joins, which
# Compose names after the project directory, so it is NOT fixed at 172.17.0.1.
# `host.docker.internal` is mapped to the host gateway in docker-compose.yml and
# is the portable choice; override OLLAMA_BASE_URL where that is unavailable.
OLLAMA_BASE_URL = os.environ.get("OLLAMA_BASE_URL", "http://host.docker.internal:11434")
OLLAMA_MODEL = os.environ.get("OLLAMA_MODEL", "mistral")

llm = OllamaLLM(
    model=OLLAMA_MODEL,
    base_url=OLLAMA_BASE_URL,
    temperature=0.1,
    format="json"
)


class AlertPayload(BaseModel):
    alerts: list


def _model_tiebreak(alert_name, severity, description):
    """Ask the model to break a tie between FM-01 and FM-02.

    The prompt is deliberately the one the evaluation measured: the system
    prompt, the escalation clause, and an alert context that does NOT contain
    the failure_mode label. Changing its shape invalidates the measured 0.900
    on ambiguous alerts, so change it and re-run experiments/ together.
    """
    escape = ('\n\nIf the alert does not match any of FM-01..FM-04, respond with '
              '"failure_mode": "ESCALATE" and do not select a playbook.')
    context = (f"\n\nAlert received: {alert_name}\nSeverity: {severity}\n"
               f"Description: {description}\n\nClassify this alert.\n")
    decision = json.loads(llm.invoke(SYSTEM_PROMPT + escape + context))
    return decision.get("failure_mode")


def _narrate(alert_name, description, mode, playbook, outcome):
    """One sentence for the audit log. Never affects the action taken."""
    if not NARRATE:
        return ""
    try:
        prompt = (f'Alert: {alert_name}. Description: {description}. '
                  f'Action taken: {playbook or "none"} for {mode}. Outcome: {outcome}. '
                  'Respond with JSON only: {"reasoning": "one sentence for an operator"}')
        return json.loads(llm.invoke(prompt)).get("reasoning", "")
    except Exception:
        return ""


async def _act_on_timeout(token, alert_name, mode, playbook):
    """Proceed unattended once the approval window expires."""
    await asyncio.sleep(APPROVAL_TIMEOUT)
    try:
        with open(PENDING) as f:
            content = f.read()
    except FileNotFoundError:
        return                      # an operator answered; nothing to do
    if token not in content:
        return                      # superseded by a later alert

    if playbook is None:
        # Outside the catalogue: there is no action whose effect we can predict,
        # so the safest thing is still to do nothing. Re-notify instead.
        write_audit_log({"failure_mode": mode, "action": "TIMEOUT_NO_ACTION",
                         "outcome": "AWAITING_OPERATOR",
                         "reasoning": f"{alert_name} is outside the catalogue; no playbook "
                                      f"to execute, so no action taken after {APPROVAL_TIMEOUT}s"})
        notify_operator(f"INFRAAGENT: {alert_name} still needs a human. No automatic "
                        f"action is available for it. Run 'agent-check'.")
        return

    result = run_playbook(playbook, extra_vars={"cbt_container": CBT_CONTAINER})
    write_audit_log({
        "failure_mode": mode,
        "action": f"EXECUTED_AFTER_TIMEOUT: {playbook}",
        "outcome": "SUCCESS" if result["success"] else f"FAILED: {describe_failure(result)}",
        "reasoning": f"No operator response within {APPROVAL_TIMEOUT}s; proceeded with the "
                     f"action the alert rule indicates",
    })
    if os.path.exists(PENDING):
        os.remove(PENDING)


@app.post("/alert")
async def handle_alert(payload: AlertPayload):
    for alert in payload.alerts:
        labels = alert.get("labels", {})
        alert_name = labels.get("alertname", "Unknown")
        failure_mode = labels.get("failure_mode", "UNKNOWN")
        severity = labels.get("severity", "warning")
        description = alert.get("annotations", {}).get("description", "No description")

        if alert.get("status", "firing") != "firing":
            continue

        recurrence = check_recurring_failure(failure_mode)
        if recurrence["escalate"]:
            severity = "critical"
            description = f"RECURRING ({recurrence['occurrences']} in window): {description}"

        # Route on the alert rule's own label. The model is consulted only when
        # the description carries both a saturation and a service-down signal,
        # and its answer is constrained to the catalogue. See tools.route_alert.
        decision = route_alert(
            failure_mode, description,
            tiebreak=(lambda d: _model_tiebreak(alert_name, severity, d)),
        )
        mode, playbook = decision["mode"], decision["playbook"]
        source = decision["source"]

        if decision["requires_approval"]:
            token = uuid.uuid4().hex[:12]
            write_audit_log({
                "failure_mode": mode,
                "action": f"AWAITING_APPROVAL: {playbook or 'no mapped action'}",
                "outcome": "PENDING",
                "reasoning": f"routed by {source}; token {token}",
            })
            guidance = (
                "This alert is not in the agent's catalogue. It has NOT been acted on.\n"
                "Inspect the server and decide what is needed.\n"
                if playbook is None else
                "The monitoring target is not responding. Check that the server is\n"
                "powered and reachable, that the exporter is running, and that local\n"
                "network cabling and the switch are sound.\n"
            )
            with open(PENDING, "w") as f:
                f.write("APPROVAL REQUIRED\n")
                f.write(f"Alert: {alert_name}\n")
                f.write(f"Failure mode: {mode}\n")
                f.write(f"Proposed action: {playbook or 'NONE'}\n")
                f.write(f"Routed by: {source}\n")
                f.write(f"Token: {token}\n\n")
                f.write(guidance)
                if APPROVAL_TIMEOUT and playbook:
                    f.write(f"If nobody answers within {APPROVAL_TIMEOUT} seconds, the agent\n"
                            f"will proceed with the action above and record that it did so.\n")
                f.write("Type Y to approve or N to reject at the prompt below.\n")

            notify = notify_operator(
                f"INFRAAGENT ALERT: {alert_name} ({mode}). "
                + ("No automatic action is available; a human is required. "
                   if playbook is None else
                   "The monitoring target is not responding: check the server, the exporter "
                   "and local network hardware. ")
                + "Run 'agent-check' on this server, then type Y or N when prompted."
            )
            write_audit_log({
                "failure_mode": mode, "action": "NOTIFY_OPERATOR",
                "outcome": "SUCCESS" if notify.get("success")
                           else f"FAILED: {notify.get('error') or notify.get('stderr', 'unknown')}",
                "reasoning": "wall broadcast attempted",
            })
            if APPROVAL_TIMEOUT:
                asyncio.create_task(_act_on_timeout(token, alert_name, mode, playbook))
            continue

        result = run_playbook(playbook, extra_vars={"cbt_container": CBT_CONTAINER})
        outcome = "SUCCESS" if result["success"] else f"FAILED: {describe_failure(result)}"
        write_audit_log({
            "failure_mode": mode,
            "action": f"EXECUTED: {playbook}",
            "outcome": outcome,
            "reasoning": _narrate(alert_name, description, mode, playbook, outcome)
                         or f"routed by {source}",
        })

    return {"status": "processed"}


@app.post("/approve")
async def approve_action():
    try:
        with open(PENDING) as f:
            pending = parse_pending(f.read())
    except FileNotFoundError:
        raise HTTPException(status_code=404, detail="No pending approval found")

    mode = pending["mode"] or "UNKNOWN"
    if pending["playbook"] is None:
        # Nothing mapped to run. Record the operator's acknowledgement and clear
        # the prompt; do not invent an action to execute.
        write_audit_log({
            "failure_mode": mode,
            "action": "OPERATOR_ACKNOWLEDGED: no mapped action",
            "outcome": "NO_ACTION_TAKEN",
            "reasoning": f"{pending['alert']} is outside the catalogue; operator acknowledged",
        })
        os.remove(PENDING)
        return {"status": "acknowledged", "outcome": "no mapped action"}

    result = run_playbook(pending["playbook"], extra_vars={"cbt_container": CBT_CONTAINER})
    outcome = "SUCCESS" if result["success"] else f"FAILED: {describe_failure(result)}"
    write_audit_log({
        "failure_mode": mode,
        "action": f"APPROVED_AND_EXECUTED: {pending['playbook']}",
        "outcome": outcome,
        "reasoning": f"Operator approved; routed by {pending['source'] or 'unknown'}",
    })
    os.remove(PENDING)
    return {"status": "executed", "outcome": outcome}


@app.post("/reject")
async def reject_action():
    mode = "UNKNOWN"
    if os.path.exists(PENDING):
        with open(PENDING) as f:
            mode = parse_pending(f.read())["mode"] or "UNKNOWN"
        os.remove(PENDING)
    write_audit_log({
        "failure_mode": mode,
        "action": "OPERATOR_REJECTED",
        "outcome": "ACTION_CANCELLED",
        "reasoning": "Operator rejected the proposed action",
    })
    return {"status": "rejected"}


@app.post("/acknowledge/{alert_name}")
async def acknowledge_alert(alert_name: str):
    """Manually suppress an active alert (FR-07)."""
    write_audit_log({
        "failure_mode": "MANUAL",
        "action": f"ACKNOWLEDGED: {alert_name}",
        "outcome": "SUPPRESSED_BY_OPERATOR",
        "reasoning": "Operator manually acknowledged alert"
    })
    return {"status": "acknowledged", "alert": alert_name}


@app.get("/log")
async def get_audit_log(lines: int = 50):
    """Real-time audit log query (FR-08)."""
    return {"log": read_audit_log(lines)}


@app.get("/status")
async def get_status():
    """Unified status view — CBT health, InfraAgent status, resources (FR-10)."""
    import subprocess
    import requests

    try:
        # The CBT application is a container, not a systemd unit. The previous
        # implementation shelled out to `systemctl is-active` over SSH and could
        # only ever return "unknown" or "inactive".
        cbt_check = subprocess.run(
            ["/usr/bin/docker", "inspect", "-f", "{{.State.Status}}", CBT_CONTAINER],
            capture_output=True, text=True, timeout=10
        )
        cbt_status = cbt_check.stdout.strip() or "unknown"
    except Exception as e:
        cbt_status = f"unknown ({str(e)})"

    try:
        with open("/proc/meminfo", "r") as f:
            meminfo = {}
            for line in f:
                parts = line.split()
                if len(parts) >= 2:
                    meminfo[parts[0].rstrip(":")] = parts[1]
        total_mb = int(meminfo.get("MemTotal", 0)) // 1024
        available_mb = int(meminfo.get("MemAvailable", 0)) // 1024
        used_mb = total_mb - available_mb
        memory = f"Total: {total_mb}MB | Used: {used_mb}MB | Available: {available_mb}MB"
    except Exception:
        memory = "unavailable"

    try:
        r = requests.get("http://prometheus:9090/-/healthy", timeout=5)
        prometheus_status = "healthy" if r.status_code == 200 else "unhealthy"
    except Exception:
        prometheus_status = "unreachable"

    pending = os.path.exists(PENDING)

    return {
        "infraagent_status": "RUNNING",
        "cbt_application": cbt_status,
        "prometheus": prometheus_status,
        "pending_approval": pending,
        "memory": memory,
        "last_log_entries": read_audit_log(5)
    }


if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="0.0.0.0", port=8000)
