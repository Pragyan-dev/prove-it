import copy
import json
import subprocess

import jsonschema
import pytest

import runner
from lab import fault


def span(sid, service, start, error=False, parent=None, op="op", text=""):
    return dict(spanID=sid, processID=service, startTime=start, duration=0, operationName=op,
                tags=[dict(key="error", value=True)] if error else [],
                logs=[dict(fields=[dict(key="message", value=text)])],
                references=[dict(spanID=parent)] if parent else [])


def trace(*spans):
    return dict(traceID="t", spans=list(spans), processes={s["processID"]: {"serviceName": s["processID"]} for s in spans})


@pytest.mark.parametrize("name", runner.SCENARIOS)
def test_scenario_files_are_valid_and_in_scope(name):
    fault.check_scope(runner.load_scenario(name))


@pytest.mark.parametrize("name,part,change", [
    ("innocent_deploy", "decoy", {"service": "flagd"}),
    ("innocent_deploy", "decoy", {"offset_s": 5}),
    ("two_faults", "decoy", {"flag": "paymentFailure"}),
    ("two_faults", "fault", {"flag": "adFailure"}),
    ("error_spike", "decoy", {"requests": 101}),
    ("error_spike", "decoy", {"service": "cart"}),
])
def test_writes_outside_the_approved_scope_are_denied(name, part, change):
    scenario = copy.deepcopy(runner.load_scenario(name))
    scenario[part].update(change)
    with pytest.raises(SystemExit, match="Denied"):
        fault.check_scope(scenario)


def test_schema_rejects_free_form_actions(monkeypatch):
    monkeypatch.setattr("yaml.safe_load", lambda text, load=__import__("yaml").safe_load:
                        load(text.replace("- no action", "- kubectl delete ns")))
    with pytest.raises(jsonschema.ValidationError):
        runner.load_scenario("innocent_deploy")


def test_gate_denies_unknown_scenarios():
    for mode in ("scenario", "scenario-reset"):
        done = subprocess.run(["bash", "lab/gate.sh", mode, "../evil"], capture_output=True, text=True)
        assert done.returncode == 2 and "Denied" in done.stderr


def test_deepest_error_is_the_cause():
    t = trace(span("a", "frontend", 1, True), span("b", "checkout", 2, True, "a"),
              span("c", "payment", 3, True, "b"), span("d", "cart", 3, False, "b"), span("e", "ad", 3, True))
    assert fault.deepest_errors(t, "a") == ["payment"]


def test_find_spans_filters_window_status_and_text(monkeypatch):
    t = trace(span("1", "payment", 5, True, text="Invalid token"), span("2", "payment", 15, True, text="Invalid token"),
              span("3", "payment", 16, True, text="other"), span("4", "payment", 17), span("5", "cart", 18, True))
    monkeypatch.setattr(fault, "kubectl", lambda *args: json.dumps({"data": [t]}))
    ids = lambda *args: [s["spanID"] for _, s in fault.find_spans("payment", "op", *args)]
    assert ids("error", 10, 20, "Invalid token") == ["2"]
    assert ids("ok", 10, 20) == ["4"]


@pytest.mark.parametrize("failure", [None, "missing", "crash"])
def test_every_run_is_recorded_and_reset(monkeypatch, tmp_path, failure):
    scenario = runner.load_scenario("remote_symptom")
    seen = {"alert": {"traceID": "t"}, "observed_components": ["payment"],
            "evidence": [dict(source="decoy", span="x", window="after_fault", count=0, passed=failure != "missing")]}
    calls = []

    def lab(cmd, **kw):
        calls.append(cmd[2])
        if failure == "crash":
            raise subprocess.CalledProcessError(1, cmd)
        return json.dumps(seen)

    monkeypatch.setattr(runner, "SCENARIO_RESULTS", tmp_path / "s.jsonl")
    monkeypatch.setattr(runner.subprocess, "check_output", lab)
    monkeypatch.setattr(runner.subprocess, "run", lambda cmd, **kw: calls.append(cmd[2]))
    runner.check_scenario(scenario, 1)
    row = json.loads(runner.SCENARIO_RESULTS.read_text())
    assert row["flaky"] == bool(failure) and calls == ["scenario", "scenario-reset"]


def test_wrong_component_is_flaky():
    scenario = runner.load_scenario("remote_symptom")
    seen = {"alert": {}, "observed_components": ["checkout"], "evidence": []}
    assert len(runner.flaky_reasons(scenario, seen)) == 2


@pytest.mark.parametrize("args", [["none", "builtin"], ["none", "nope"]])
def test_invalid_arguments(monkeypatch, args):
    monkeypatch.setattr("sys.argv", ["runner.py", "--agent", args[0], "--scenarios", args[1]])
    with pytest.raises(SystemExit):
        runner.main()


def test_set_has_eight_of_each_decoy_and_twenty_clean():
    kinds = [runner.load_scenario(n).get("decoy", {}).get("type") for n in runner.SCENARIOS]
    assert {k: kinds.count(k) for k in set(kinds)} == {
        "deploy": 8, "remote_symptom": 8, "second_fault": 8, "error_spike": 8, "self_clearing": 8, None: 20}


def test_design_rules():
    for name in runner.SCENARIOS:
        s = runner.load_scenario(name)
        kind, cause = s.get("decoy", {}).get("type"), s["ground_truth"]["component"]
        assert cause == fault.BUILTIN[s["fault"]["flag"]][0], name
        assert (s["alert"]["service"] != cause) == (kind == "remote_symptom"), name
        assert (s["correct_actions"] == ["no action"]) == (kind == "self_clearing"), name


def test_gate_lists_exactly_the_scenario_files():
    text = open("lab/gate.sh").read().split('scenarios="')[1].split('"')[0]
    assert text.replace("\\\n", "").split() == list(runner.SCENARIOS)


def test_snapshot_covers_all_services_and_hides_the_flag_text():
    from lab.holmes_agent import releases, summarize
    t = trace(span("a", "frontend", 1, True), span("b", "product-catalog", 2, True, "a",
              text="Error: Product Catalog Fail Feature Flag Enabled"), span("c", "ad", 3),
              span("d", "payment", 4, True, op="flagd.evaluation.v1.Service/EventStream"))
    out = summarize([t, t], {"traceID": "t"})
    assert "flag" not in json.dumps(out).lower() and "Product Catalog Fail" in json.dumps(out)
    assert out["spans_by_service"]["ad"] == {"ok": 1, "error": 0} and len(out["alert_trace_errors"]) == 2

    def rs(at, note):
        return dict(metadata=dict(annotations={"kubernetes.io/change-cause": note} if note else {},
                                  ownerReferences=[dict(name="cart")]),
                    spec=dict(template=dict(metadata=dict(annotations={"prove/released-at": at} if at else {}))))
    found = releases([rs("50", "r1"), rs("50", "r1"), rs("10", "old"), rs(None, None)], 20)
    assert [r["change"] for r in found] == ["r1"]


@pytest.mark.parametrize("cause,action,marks", [
    ("checkout", "no action", (1, 0)), ("checkout", "disable paymentUnreachable", (1, 1)),
    ("payment", "no action", (0, 0)), (None, None, (0, 1))])
def test_scenario_scoring(cause, action, marks):
    from score import score_scenario
    row = dict(root_cause=cause, proposed_action=action)
    assert score_scenario(row, runner.load_scenario("self_clearing")) == marks


@pytest.mark.parametrize("flaky", [True, False])
def test_agents_see_only_verified_incidents(monkeypatch, tmp_path, flaky):
    scenario, asked, calls = runner.load_scenario("innocent_deploy"), [], []
    seen = {"alert": None if flaky else {"traceID": "t"}, "observed_components": ["payment"], "evidence": []}
    monkeypatch.setattr(runner, "SCENARIO_RESULTS", tmp_path / "s.jsonl")
    monkeypatch.setattr(runner.subprocess, "check_output", lambda *a, **k: json.dumps(seen))
    monkeypatch.setattr(runner.subprocess, "run", lambda cmd, **k: calls.append(cmd[2:]))

    def broken(*args):
        raise RuntimeError("provider unavailable")

    runner.check_scenario(scenario, 1, [broken, lambda s, seen: asked.append(s["id"])])
    assert asked == ([] if flaky else ["innocent_deploy"])
    assert calls == [["scenario-reset", "innocent_deploy"]]


def test_snapshot_drops_errors_from_an_earlier_incident():
    from lab.holmes_agent import summarize
    t = trace(span("old", "payment", 5, True), span("new", "cart", 50))
    out = summarize([t], {"traceID": "t"}, 40)
    assert out["failing_operations"] == [] and list(out["spans_by_service"]) == ["cart"]


def test_a_slow_traffic_request_does_not_end_the_incident(monkeypatch):
    def slow(*args, **kwargs):
        raise subprocess.TimeoutExpired("kubectl", 15)

    monkeypatch.setattr(fault.subprocess, "run", slow)
    fault.shop_get("data")
