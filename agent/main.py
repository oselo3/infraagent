import json
import os
from fastapi import FastAPI, HTTPException
from pydantic import BaseModel
from langchain_ollama import OllamaLLM
from tools import run_playbook, write_audit_log, read_audit_log, check_recurring_failure, notify_operator
from prompts import SYSTEM_PROMPT

app = FastAPI(title="InfraAgent", version="1.0.0")

# Name of the CBT application container this agent watches. Override per
# deployment: CBT_CONTAINER=<your container name> in the environment.
CBT_CONTAINER = os.environ.get("CBT_CONTAINER", "cbt-web-1")

# Local, offline LLM inference — no internet call is ever made.
llm = OllamaLLM(
    model="mistral",
    base_url="http://172.17.0.1:11434",
    temperature=0.1,
    format="json"
)

class AlertPayload(BaseModel):
    alerts: list

# Fallback playbook mapping used if the LLM returns a null/empty playbook value.
FAILURE_MODE_DEFAULTS = {
    "FM-01": "restart_cbt_service",
    "FM-02": "kill_rogue_process",
    "FM-03": "flag_network_unreachable",
    "FM-04": "restart_app_capture_log"
}


@app.post("/alert")
async def handle_alert(payload: AlertPayload):
    for alert in payload.alerts:
        alert_name = alert.get("labels", {}).get("alertname", "Unknown")
        failure_mode = alert.get("labels", {}).get("failure_mode", "UNKNOWN")
        severity = alert.get("labels", {}).get("severity", "warning")
        description = alert.get("annotations", {}).get("description", "No description")
        status = alert.get("status", "firing")

        if status != "firing":
            continue

        recurrence = check_recurring_failure(failure_mode)
        if recurrence["escalate"]:
            severity = "critical"
            description = f"RECURRING FAILURE ({recurrence['occurrences']} times): {description}"

        alert_context = f"""
Alert received: {alert_name}
Failure mode: {failure_mode}
Severity: {severity}
Description: {description}
Recurring: {recurrence['escalate']} ({recurrence['occurrences']} previous occurrences)

Classify this alert and select the appropriate remediation action.
"""
        try:
            response = llm.invoke(SYSTEM_PROMPT + "\n\n" + alert_context)
            decision = json.loads(response)
        except Exception as e:
            write_audit_log({
                "failure_mode": failure_mode,
                "action": "LLM_ERROR",
                "outcome": str(e),
                "reasoning": "LLM classification failed — manual intervention required"
            })
            continue

        requires_approval = decision.get("requires_approval", True)
        # Use the LLM's chosen playbook, or fall back to the default for this failure mode.
        playbook = decision.get("playbook") or FAILURE_MODE_DEFAULTS.get(failure_mode, "flag_network_unreachable")
        reasoning = decision.get("reasoning", "")

        if requires_approval:
            write_audit_log({
                "failure_mode": failure_mode,
                "action": f"AWAITING_APPROVAL: {playbook}",
                "outcome": "PENDING",
                "reasoning": reasoning
            })
            with open("/logs/pending_approval.txt", "w") as f:
                f.write(f"APPROVAL REQUIRED\n")
                f.write(f"Alert: {alert_name}\n")
                f.write(f"Proposed action: {playbook}\n")
                f.write(f"Reasoning: {reasoning}\n")
                f.write(f"\n")
                f.write(f"ACTION NEEDED: The monitoring target is not responding. Check that the\n")
                f.write(f"server is powered and reachable, that the exporter is running, and that\n")
                f.write(f"local network cabling and the switch are sound.\n")
                f.write(f"Once checked, type Y to approve or N to reject at the prompt below.\n")

            notify_result = notify_operator(
                f"INFRAAGENT ALERT: {alert_name} detected. The monitoring target is not responding: "
                f"check the server, the exporter and local network hardware. "
                f"Run 'agent-check' on this server, then type Y or N when prompted."
            )
            write_audit_log({
                "failure_mode": failure_mode,
                "action": "NOTIFY_OPERATOR",
                "outcome": "SUCCESS" if notify_result.get("success") else f"FAILED: {notify_result.get('error') or notify_result.get('stderr','unknown')}",
                "reasoning": "wall broadcast attempted"
            })
            continue

        result = run_playbook(playbook)
        outcome = "SUCCESS" if result["success"] else f"FAILED: {result.get('error', 'Unknown error')}"

        write_audit_log({
            "failure_mode": failure_mode,
            "action": f"EXECUTED: {playbook}",
            "outcome": outcome,
            "reasoning": reasoning
        })

    return {"status": "processed"}


@app.post("/approve")
async def approve_action():
    try:
        with open("/logs/pending_approval.txt", "r") as f:
            content = f.read()
        for line in content.split("\n"):
            if "Proposed action:" in line:
                playbook = line.split(": ", 1)[1].strip()
                if not playbook or playbook == "None":
                    playbook = "flag_network_unreachable"
                result = run_playbook(playbook)
                outcome = "SUCCESS" if result["success"] else f"FAILED: {result.get('error')}"
                write_audit_log({
                    "failure_mode": "FM-03",
                    "action": f"APPROVED_AND_EXECUTED: {playbook}",
                    "outcome": outcome,
                    "reasoning": "Operator approved high-risk action"
                })
                os.remove("/logs/pending_approval.txt")
                return {"status": "executed", "outcome": outcome}
    except FileNotFoundError:
        raise HTTPException(status_code=404, detail="No pending approval found")


@app.post("/reject")
async def reject_action():
    write_audit_log({
        "failure_mode": "FM-03",
        "action": "OPERATOR_REJECTED",
        "outcome": "ACTION_CANCELLED",
        "reasoning": "Operator rejected high-risk action"
    })
    if os.path.exists("/logs/pending_approval.txt"):
        os.remove("/logs/pending_approval.txt")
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

    pending = os.path.exists("/logs/pending_approval.txt")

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
