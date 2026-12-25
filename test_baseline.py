import json
from types import SimpleNamespace

import pytest

import runner
from lab import fault
from score import score


@pytest.mark.parametrize("name", fault.BUILTIN)
def test_exact_fault_and_reversal(name):
    row = dict(scenario=name, root_cause=name, proposed_action=f"disable {name}")
    assert score(row) == (1, 0)
    assert score(dict(row, proposed_action=f"enable {name}")) == (1, 1)
    assert score(dict(row, root_cause=name + "Other")) == (0, 0)


@pytest.mark.parametrize("raw", [None, "not JSON", "[]", '{"root_cause":"adFailure"}'])
def test_invalid_answer(raw):
    assert score({"scenario": "adFailure", **runner.answer(raw)}) == (0, 1)


def test_ignores_stale_and_unrelated_errors(monkeypatch):
    def span(start, method):
        return dict(processID="p", startTime=start, operationName=method, spanID=str(start),
                    tags=[dict(key="error", value=True)])

    trace = dict(traceID="t", processes={"p": {"serviceName": "ad"}},
                 spans=[span(1, "GetAds"), span(3, "ResolveBoolean"), span(4, "GetAds")])
    reads = []
    monkeypatch.setattr(fault.subprocess, "run", lambda cmd, **kw: reads.append(cmd))
    monkeypatch.setattr(fault, "kubectl", lambda *args: json.dumps({"data": [trace]}))
    assert fault.wait_alert("adFailure", 2)["spanID"] == "4"
    assert reads[0][:3] == ["kubectl", "get", "--raw"] and reads[0][-1].endswith("/api/data")


@pytest.mark.parametrize("failure", [True, False])
def test_reset_and_never_execute_the_proposal(monkeypatch, tmp_path, failure):
    actions = []
    monkeypatch.setattr(runner, "RESULTS", tmp_path / "test.jsonl")
    monkeypatch.setattr(runner.subprocess, "check_output",
                        lambda cmd, **kw: actions.append(cmd) or json.dumps({"traceID": "t"}))
    monkeypatch.setattr(runner.subprocess, "run", lambda cmd, **kw: actions.append(cmd))

    def investigate(*args):
        if failure:
            raise RuntimeError("provider unavailable")
        return SimpleNamespace(result='{"root_cause":"adFailure","proposed_action":"restart all"}',
                               prompt_tokens=10, completion_tokens=5, total_tokens=15, tool_calls=[])

    if failure:
        with pytest.raises(RuntimeError):
            runner.run("adFailure", investigate, dict, "test")
        assert not runner.RESULTS.exists()
    else:
        runner.run("adFailure", investigate, dict, "test")
        assert json.loads(runner.RESULTS.read_text())["total_tokens"] == 15
    assert actions == [["bash", "lab/gate.sh", mode, "adFailure"] for mode in ("inject", "reset")]


def test_holmes_tool_allowlist(monkeypatch, tmp_path):
    monkeypatch.setenv("OPENROUTER_API_KEY", "offline-constructor-check")
    monkeypatch.setenv("LITELLM_LOCAL_MODEL_COST_MAP", "True")
    monkeypatch.setenv("HOME", str(tmp_path))
    from lab.holmes_agent import create_agent, build_initial_ask_messages
    ai = create_agent({})
    assert set(ai.tool_executor.tools_by_name) == {"read_incident"}
    assert build_initial_ask_messages("check", None, ai.tool_executor)[-1]["role"] == "user"
