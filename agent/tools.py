import os
import re
import subprocess
import json
from datetime import datetime, timedelta
from pathlib import Path

AUDIT_LOG = "/logs/audit.log"
PLAYBOOK_DIR = "/ansible/playbooks"
INVENTORY = "/ansible/inventory.ini"
PRIVATE_KEY = "/root/.ssh/infraagent_key"

# Playbooks that must run against the HOST rather than inside the agent
# container. Anything that inspects or signals host processes belongs here:
# the container has its own PID namespace, so `ansible_connection=local`
# silently sees nothing.
HOST_TARGETED = {"kill_rogue_process"}

# ---------------------------------------------------------------- routing
#
# The alert rule names the condition it detects, and writes that as the
# `failure_mode` label. Routing on that label is both faster and more accurate
# than asking a model to re-derive it: measured over 243 unlabelled alerts, a
# lookup on the alert name scores 0.959 against 0.745-0.823 for Mistral 7B
# (see experiments/). The model is consulted only where the label cannot
# express the answer, and never gets to choose outside the catalogue.

CATALOGUE = {
    "FM-01": "restart_cbt_service",
    "FM-02": "kill_rogue_process",
    "FM-03": "flag_network_unreachable",
    "FM-04": "restart_app_capture_log",
}

# FM-03 is risk-gated by design: it may require physical intervention, so it is
# never auto-executed on first pass.
APPROVAL_REQUIRED = {"FM-03"}
AUTO_EXECUTE = set(CATALOGUE) - APPROVAL_REQUIRED

# An alert carrying BOTH a saturation signal and a service-down signal cannot be
# routed by name alone, because the name reflects whichever rule fired. These
# are the cases the model is better at: 0.900 against 0.667 for the lookup.
SATURATION_CUE = re.compile(r"cpu|memory|oom|saturat", re.I)
SERVICE_DOWN_CUE = re.compile(
    r"not responding|not answering|unresponsive|health check failing|"
    r"stopped running|serving 500", re.I)
TIEBREAK_CANDIDATES = ("FM-01", "FM-02")


def is_ambiguous(description: str) -> bool:
    """True when both a saturation and a service-down signal are present."""
    d = description or ""
    return bool(SATURATION_CUE.search(d) and SERVICE_DOWN_CUE.search(d))


def route_alert(failure_mode: str, description: str, tiebreak=None) -> dict:
    """Decide the action for an alert. Deterministic unless the alert is ambiguous.

    `tiebreak` is an optional callable returning a failure mode for ambiguous
    alerts. Its answer is accepted only if it names one of TIEBREAK_CANDIDATES;
    anything else, including an exception, falls back to the rule's own label.
    The model can therefore never introduce a mode the catalogue does not hold.

    Returns mode, playbook, source and requires_approval. An alert outside the
    catalogue returns mode ESCALATE and no playbook: it is never auto-remediated.
    """
    if failure_mode not in CATALOGUE:
        return {"mode": "ESCALATE", "playbook": None, "source": "closed-catalogue",
                "requires_approval": True}

    mode, source = failure_mode, "alert-rule"
    if tiebreak is not None and is_ambiguous(description):
        answer, failure = "", None
        try:
            answer = (tiebreak(description) or "").strip().upper()
        except Exception as exc:
            # Record the exception, not merely that there was one. "<empty or
            # error>" is undiagnosable: a refusal, a parse failure and an
            # unreachable model server all look identical.
            failure = f"{type(exc).__name__}: {exc}"[:120]
        if failure:
            return {"mode": mode, "playbook": CATALOGUE[mode],
                    "source": f"alert-rule (tiebreak failed: {failure})",
                    "requires_approval": mode in APPROVAL_REQUIRED}
        if answer in TIEBREAK_CANDIDATES:
            mode, source = answer, "model-tiebreak"
        else:
            # Keep what it said. "unusable" without the answer is undiagnosable,
            # and the answer distinguishes a refusal from malformed output.
            raw = answer if answer else "<empty or error>"
            source = f"alert-rule (tiebreak rejected: {raw[:60]})"

    return {"mode": mode, "playbook": CATALOGUE[mode], "source": source,
            "requires_approval": mode in APPROVAL_REQUIRED}


def parse_pending(content: str) -> dict:
    """Read a pending-approval file into its fields.

    playbook is None when the file records no mapped action. An earlier version
    of the approval endpoint substituted a default playbook in that case, which
    meant approving "no action available" executed something. Returning None is
    the whole point: the caller must handle absence rather than paper over it.
    """
    out = {"alert": None, "mode": None, "playbook": None, "token": None, "source": None}
    keys = {"Alert": "alert", "Failure mode": "mode", "Proposed action": "playbook",
            "Token": "token", "Routed by": "source"}
    for line in (content or "").splitlines():
        for prefix, key in keys.items():
            if line.startswith(prefix + ":"):
                out[key] = line.split(":", 1)[1].strip() or None
    if out["playbook"] in ("NONE", "None", "none", ""):
        out["playbook"] = None
    if out["playbook"] is not None and out["playbook"] not in PLAYBOOK_MAP:
        out["playbook"] = None      # never execute a name the catalogue lacks
    return out


PLAYBOOK_MAP = {
    "restart_cbt_service": "restart_cbt_service.yml",
    "kill_rogue_process": "kill_rogue_process.yml",
    "flag_network_unreachable": "flag_network_unreachable.yml",
    "restart_app_capture_log": "restart_app_capture_log.yml"
}


def describe_failure(result: dict) -> str:
    """One line saying WHY a playbook failed.

    Ansible writes interpreter-discovery and deprecation warnings to stderr and
    the actual task failure to stdout, so reading stderr first reports the
    warning and hides the failure. Both streams are scanned, warnings are
    discarded, and Ansible's own `msg` field is preferred because it is the
    sentence a human wrote.
    """
    if result.get("error"):
        return result["error"]

    lines = []
    for stream in ("stdout", "stderr"):
        lines += [l.strip() for l in (result.get(stream) or "").splitlines() if l.strip()]
    lines = [l for l in lines if not l.lstrip().startswith(("[WARNING]", "[DEPRECATION"))]
    if not lines:
        return "non-zero exit with no output"

    # 1. the message the playbook author wrote, if Ansible emitted one
    for line in reversed(lines):
        m = re.search(r'"msg":\s*"((?:[^"\\]|\\.)*)"', line)
        if m:
            return m.group(1).replace('\\n', ' ').strip()[:400]
    # 2. otherwise the failing task line
    for line in reversed(lines):
        if any(k in line for k in ("fatal:", "FAILED!", "ERROR!", "unreachable")):
            return line[:400]
    # 3. otherwise whatever it last said
    return lines[-1][:400]


def run_playbook(playbook_name: str, extra_vars: dict = None) -> dict:
    """Execute an Ansible playbook (locally, via Docker socket) and return the result."""
    if playbook_name not in PLAYBOOK_MAP:
        return {"success": False, "error": f"Unknown playbook: {playbook_name}"}

    playbook_path = f"{PLAYBOOK_DIR}/{PLAYBOOK_MAP[playbook_name]}"

    env = os.environ.copy()
    if playbook_name in HOST_TARGETED:
        inventory = "/ansible/inventory_host.ini"
        env["ANSIBLE_CONFIG"] = "/ansible/ansible_host.cfg"
    else:
        inventory = INVENTORY

    try:
        result = subprocess.run(
            [
                "ansible-playbook", playbook_path,
                "-i", inventory,
                "--private-key", PRIVATE_KEY,
                "-v",
            ] + (["-e", json.dumps(extra_vars)] if extra_vars else []),
            capture_output=True,
            text=True,
            timeout=120,
            env=env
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
    """Count occurrences of a failure mode within the last `window_minutes`.

    The window is applied; an unwindowed count grows without bound over the
    life of the log and makes every failure look like a recurrence.
    """
    cutoff = datetime.utcnow() - timedelta(minutes=window_minutes)
    try:
        with open(AUDIT_LOG, 'r') as f:
            lines = f.readlines()
        recent = []
        for l in lines:
            if failure_mode not in l:
                continue
            stamp = l.split(" | ", 1)[0].strip().rstrip("Z")
            try:
                if datetime.fromisoformat(stamp) >= cutoff:
                    recent.append(l)
            except ValueError:
                continue
        return {
            "failure_mode": failure_mode,
            "occurrences": len(recent),
            "escalate": len(recent) >= 2
        }
    except FileNotFoundError:
        return {"failure_mode": failure_mode, "occurrences": 0, "escalate": False}
