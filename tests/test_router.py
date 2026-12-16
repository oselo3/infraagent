"""Tests for the deterministic alert router.

The router replaced a design in which the model chose the action. These tests
pin the two properties that mattered: the model can never introduce an action
outside the catalogue, and an alert the catalogue does not cover is never
auto-remediated.
"""
import sys, pathlib
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent / "agent"))
import tools

CLEAN_DOWN = "The CBT application is not responding to HTTP requests on site-07:9101"
CLEAN_CPU = "CPU usage is 88% on site-07:9100"
AMBIGUOUS = "CPU usage is 91% on site-07:9100 and the CBT application is not responding"


def test_unknown_mode_escalates_and_has_no_playbook():
    r = tools.route_alert("FM-99", CLEAN_DOWN)
    assert r["mode"] == "ESCALATE"
    assert r["playbook"] is None
    assert r["requires_approval"] is True


def test_missing_mode_escalates():
    assert tools.route_alert("UNKNOWN", CLEAN_DOWN)["mode"] == "ESCALATE"
    assert tools.route_alert("", CLEAN_DOWN)["mode"] == "ESCALATE"


def test_clean_alert_routes_on_the_rule():
    r = tools.route_alert("FM-01", CLEAN_DOWN)
    assert (r["mode"], r["playbook"], r["source"]) == ("FM-01", "restart_cbt_service", "alert-rule")
    assert r["requires_approval"] is False


def test_fm03_is_approval_gated():
    assert tools.route_alert("FM-03", "Scrape failed")["requires_approval"] is True


def test_other_modes_auto_execute():
    for m in ("FM-01", "FM-02", "FM-04"):
        assert tools.route_alert(m, CLEAN_CPU)["requires_approval"] is False


def test_ambiguity_detection():
    assert tools.is_ambiguous(AMBIGUOUS) is True
    assert tools.is_ambiguous(CLEAN_CPU) is False
    assert tools.is_ambiguous(CLEAN_DOWN) is False
    assert tools.is_ambiguous("") is False
    assert tools.is_ambiguous(None) is False


def test_tiebreak_is_consulted_only_when_ambiguous():
    calls = []
    tb = lambda d: calls.append(d) or "FM-02"
    tools.route_alert("FM-01", CLEAN_DOWN, tiebreak=tb)
    assert calls == [], "model must not be consulted on an unambiguous alert"
    tools.route_alert("FM-01", AMBIGUOUS, tiebreak=tb)
    assert len(calls) == 1


def test_tiebreak_answer_is_used_when_valid():
    r = tools.route_alert("FM-01", AMBIGUOUS, tiebreak=lambda d: "FM-02")
    assert r["mode"] == "FM-02"
    assert r["playbook"] == "kill_rogue_process"
    assert r["source"] == "model-tiebreak"


def test_tiebreak_cannot_escape_the_catalogue():
    """A model answer outside the two candidates is discarded, not obeyed."""
    for bad in ("FM-00", "ESCALATE", "FM-03", "restart everything", "", None):
        r = tools.route_alert("FM-01", AMBIGUOUS, tiebreak=lambda d: bad)
        assert r["mode"] == "FM-01", f"model answer {bad!r} must not be adopted"
        assert r["playbook"] in tools.CATALOGUE.values()


def test_tiebreak_failure_falls_back_to_the_rule():
    def boom(d):
        raise RuntimeError("ollama unreachable")
    r = tools.route_alert("FM-01", AMBIGUOUS, tiebreak=boom)
    assert r["mode"] == "FM-01"
    assert "tiebreak failed" in r["source"]


def test_a_broken_model_is_distinguishable_from_a_refusing_one():
    """Three outcomes that look alike in a log but need different fixes:
    the model refused, the model answered nonsense, or the call never landed."""
    refused = tools.route_alert("FM-01", AMBIGUOUS, tiebreak=lambda d: "ESCALATE")["source"]
    nonsense = tools.route_alert("FM-01", AMBIGUOUS, tiebreak=lambda d: "banana")["source"]
    broken = tools.route_alert("FM-01", AMBIGUOUS,
                               tiebreak=lambda d: (_ for _ in ()).throw(
                                   ConnectionRefusedError("Connection refused")))["source"]
    assert "rejected: ESCALATE" in refused
    assert "rejected: BANANA" in nonsense
    assert "failed: ConnectionRefusedError" in broken
    assert len({refused, nonsense, broken}) == 3, "all three must be tellable apart"


def test_rejected_tiebreak_records_what_the_model_said():
    """A bare 'unusable' is undiagnosable. The answer must survive into the log."""
    r = tools.route_alert("FM-01", AMBIGUOUS, tiebreak=lambda d: "ESCALATE")
    assert "ESCALATE" in r["source"], r["source"]
    r = tools.route_alert("FM-01", AMBIGUOUS, tiebreak=lambda d: "FM-03")
    assert "FM-03" in r["source"], r["source"]
    r = tools.route_alert("FM-01", AMBIGUOUS, tiebreak=lambda d: None)
    assert "empty or error" in r["source"], r["source"]


def test_no_route_ever_yields_an_unmapped_playbook():
    for m in list(tools.CATALOGUE) + ["FM-99", "", "UNKNOWN"]:
        r = tools.route_alert(m, AMBIGUOUS, tiebreak=lambda d: "FM-02")
        assert r["playbook"] is None or r["playbook"] in tools.PLAYBOOK_MAP




# ---------------------------------------------------------- pending parsing

PENDING_WITH_ACTION = """APPROVAL REQUIRED
Alert: MonitoringTargetUnreachable
Failure mode: FM-03
Proposed action: flag_network_unreachable
Routed by: alert-rule
Token: ab12cd34ef56

The monitoring target is not responding.
Type Y to approve or N to reject at the prompt below.
"""

PENDING_NO_ACTION = PENDING_WITH_ACTION.replace(
    "Failure mode: FM-03", "Failure mode: ESCALATE").replace(
    "Proposed action: flag_network_unreachable", "Proposed action: NONE").replace(
    "Routed by: alert-rule", "Routed by: closed-catalogue")


def test_pending_with_action_parses():
    r = tools.parse_pending(PENDING_WITH_ACTION)
    assert r["mode"] == "FM-03"
    assert r["playbook"] == "flag_network_unreachable"
    assert r["token"] == "ab12cd34ef56"
    assert r["source"] == "alert-rule"


def test_pending_without_action_yields_none_not_a_default():
    """Approving 'no action available' must not execute anything."""
    r = tools.parse_pending(PENDING_NO_ACTION)
    assert r["mode"] == "ESCALATE"
    assert r["playbook"] is None


def test_pending_rejects_a_playbook_outside_the_catalogue():
    forged = PENDING_WITH_ACTION.replace("flag_network_unreachable", "rm_minus_rf")
    assert tools.parse_pending(forged)["playbook"] is None


def test_pending_tolerates_junk():
    for junk in ("", None, "nonsense\nlines\n", "Proposed action:\n"):
        r = tools.parse_pending(junk)
        assert r["playbook"] is None




# ------------------------------------------------- failure reporting

def test_describe_failure_prefers_an_explicit_error():
    assert tools.describe_failure({"error": "timed out after 120s"}) == "timed out after 120s"


def test_describe_failure_extracts_the_ansible_reason():
    r = {"success": False, "stdout": 'TASK [x] ok\nfatal: [172.17.0.1]: FAILED! => {"msg": "No such container"}', "stderr": ""}
    assert tools.describe_failure(r) == "No such container"


def test_describe_failure_ignores_the_interpreter_warning():
    """stderr carries Ansible's warnings; stdout carries the actual failure.
    Reading stderr first reported the warning and buried the reason."""
    warning = ("[WARNING]: Host '172.17.0.1' is using the discovered Python interpreter at "
               "'/usr/bin/python3.12', but future installation of another Python interpreter "
               "could cause a different interpreter to be discovered.")
    r = {"success": False,
         "stdout": 'TASK [Abort] ***\nfatal: [172.17.0.1]: FAILED! => {"msg": "No unprotected process sustained above 50% CPU over a 2s sample. No action taken."}',
         "stderr": warning}
    out = tools.describe_failure(r)
    assert "No unprotected process" in out, out
    assert "WARNING" not in out, out


def test_describe_failure_with_only_a_warning_does_not_report_it_as_the_cause():
    warning = "[WARNING]: something cosmetic"
    assert tools.describe_failure({"success": False, "stdout": "", "stderr": warning}) \
        == "non-zero exit with no output"


def test_describe_failure_falls_back_to_the_last_line():
    assert tools.describe_failure({"stdout": "first\nlast line here", "stderr": ""}) == "last line here"


def test_describe_failure_never_returns_unknown_error():
    """The old code reported 'Unknown error' for every non-zero exit."""
    for r in ({"success": False}, {"success": False, "stdout": "", "stderr": ""}):
        assert "Unknown error" not in tools.describe_failure(r)


if __name__ == "__main__":
    import traceback
    fails = 0
    for name, fn in sorted(globals().items()):
        if name.startswith("test_"):
            try:
                fn(); print(f"  PASS  {name}")
            except Exception:
                fails += 1; print(f"  FAIL  {name}"); traceback.print_exc()
    print("ALL PASS" if not fails else f"{fails} FAILED")
    sys.exit(1 if fails else 0)
