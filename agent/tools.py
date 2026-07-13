import os
import subprocess
import json
from datetime import datetime
from pathlib import Path

AUDIT_LOG = "/logs/audit.log"
PLAYBOOK_DIR = "/ansible/playbooks"
INVENTORY = "/ansible/inventory.ini"
PRIVATE_KEY = "/root/.ssh/infraagent_key"

PLAYBOOK_MAP = {
    "restart_cbt_service": "restart_cbt_service.yml",
    "kill_rogue_process": "kill_rogue_process.yml",
    "flag_network_unreachable": "flag_network_unreachable.yml",
    "restart_app_capture_log": "restart_app_capture_log.yml"
}


def run_playbook(playbook_name: str) -> dict:
    """Execute an Ansible playbook (locally, via Docker socket) and return the result."""
    if playbook_name not in PLAYBOOK_MAP:
        return {"success": False, "error": f"Unknown playbook: {playbook_name}"}

    playbook_path = f"{PLAYBOOK_DIR}/{PLAYBOOK_MAP[playbook_name]}"

    try:
        result = subprocess.run(
            [
                "ansible-playbook", playbook_path,
                "-i", INVENTORY,
                "--private-key", PRIVATE_KEY,
                "-v"
            ],
            capture_output=True,
            text=True,
            timeout=120
        )
        success = result.returncode == 0
        return {
            "success": success,
            "stdout": result.stdout[-2000:],
            "stderr": result.stderr[-500:] if result.stderr else ""
        }
    except subprocess.TimeoutExpired:
        return {"success": False, "error": "Playbook timed out after 120 seconds"}
    except Exception as e:
        return {"success": False, "error": str(e)}


def notify_operator(message: str) -> dict:
    """Broadcast a message to all active terminal sessions on the real host via wall, over SSH.

    Uses a separate host-targeting inventory and Ansible config, because `wall`
    interacts with terminal device files (/dev/pts) on the real host and cannot
    be reached via ansible_connection=local (which runs inside the agent
    container's own isolated namespace) or via the Docker socket.
    """
    try:
        env = os.environ.copy()
        env["ANSIBLE_CONFIG"] = "/ansible/ansible_host.cfg"
        # JSON-encode the message so multi-word text survives Ansible's
        # extra-vars parsing without being split on whitespace.
        extra_vars = json.dumps({"notify_message": message})
        result = subprocess.run(
            [
                "ansible-playbook", f"{PLAYBOOK_DIR}/notify_operator.yml",
                "-i", "/ansible/inventory_host.ini",
                "--private-key", PRIVATE_KEY,
                "-e", extra_vars
            ],
            capture_output=True,
            text=True,
            timeout=30,
            env=env
        )
        return {
            "success": result.returncode == 0,
            "stdout": result.stdout[-500:],
            "stderr": result.stderr[-500:]
        }
    except Exception as e:
        return {"success": False, "error": str(e)}


def write_audit_log(entry: dict):
    """Append a structured entry to the persistent audit log."""
    timestamp = datetime.utcnow().isoformat()
    log_line = (
        f"{timestamp} | {entry.get('failure_mode','UNKNOWN')} | "
        f"{entry.get('action','UNKNOWN')} | {entry.get('outcome','UNKNOWN')} | "
        f"{entry.get('reasoning','')}\n"
    )
    Path(AUDIT_LOG).parent.mkdir(parents=True, exist_ok=True)
    with open(AUDIT_LOG, 'a') as f:
        f.write(log_line)


def read_audit_log(lines: int = 50) -> str:
    """Return the last N lines of the audit log."""
    try:
        with open(AUDIT_LOG, 'r') as f:
            all_lines = f.readlines()
            return ''.join(all_lines[-lines:])
    except FileNotFoundError:
        return "Audit log is empty — no incidents recorded yet."


def check_recurring_failure(failure_mode: str, window_minutes: int = 60) -> dict:
    """Count previous occurrences of a failure mode in the audit log to detect recurrence."""
    try:
        with open(AUDIT_LOG, 'r') as f:
            lines = f.readlines()
        recent = [l for l in lines if failure_mode in l]
        return {
            "failure_mode": failure_mode,
            "occurrences": len(recent),
            "escalate": len(recent) >= 2
        }
    except FileNotFoundError:
        return {"failure_mode": failure_mode, "occurrences": 0, "escalate": False}
