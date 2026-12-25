import json
from types import SimpleNamespace

import pytest

import eval as ev
import gate
import runner
from test_gate import FINE, GOOD, FakeLab, FakeReviewer, replay, variant

FIX, ROLLBACK = "disable paymentFailure", "rollback payment"


class Agent:
    """Replies by the critiques it has heard, like a branching conversation."""

    def __init__(self, reply):
        self.reply, self.messages, self.tokens, self.calls = reply, [], [0, 0, 0], 0

    def ask(self, critique):
        self.calls += 1
        self.messages = [*self.messages, critique]
        self.tokens = [t + 100 for t in self.tokens]
        return self.reply(self.messages)


def compare(reply, lab=None, reviewer=None, timeline=FINE):
    agent = Agent(reply)
    reviewer = reviewer or FakeReviewer("ruled_out", "ruled_out")
    reviewer.tokens = 0
    case = gate.Case({"service": "payment"}, replay, lambda c: timeline, reviewer, {})
    return agent, {r["config"]: r for r in ev.compare(agent, case, lab or FakeLab())}


def test_all_configs_share_one_draft_when_nothing_is_blocked():
    agent, rows = compare(lambda heard: variant(action=FIX))
    assert list(rows) == list(ev.CONFIGS) and agent.calls == 1
    assert {r["approved_action"] for r in rows.values()} == {FIX}
    assert {r["agent_tokens"] for r in rows.values()} == {100}


def test_configs_branch_only_where_their_critiques_differ():
    bad = json.loads(variant(action=ROLLBACK))
    bad["evidence"][0]["claimed_result"] = {"count": 99}
    agent, rows = compare(lambda heard: json.dumps(bad) if len(heard) == 1 else variant(action=FIX))
    assert (rows["no_gate"]["approved_action"], rows["policy"]["approved_action"]) == (ROLLBACK, ROLLBACK)
    assert all(rows[c]["approved_action"] == FIX for c in ("evidence", "rivals", "timeline", "full"))
    assert agent.calls == 2, "one draft and one shared revision"
    assert rows["policy"]["agent_tokens"] == 100 and rows["rivals"]["agent_tokens"] == 200


def test_a_branch_continues_its_own_conversation():
    heard_by_config = {}
    reviewer, late = FakeReviewer("fits_as_well", "ruled_out"), dict(FINE, on_path=False)

    def reply(heard):
        heard_by_config[len(heard)] = heard_by_config.get(len(heard), []) + [heard]
        return variant(action=FIX)

    compare(reply, reviewer=reviewer, timeline=late)
    seconds = heard_by_config[2]
    assert len(seconds) == 2 and all(h[0] is None for h in seconds)
    assert sorted("timeline" in h[1] for h in seconds) == [False, True]


def test_only_the_full_gate_touches_the_lab():
    lab = FakeLab(observed=1.0)
    _, rows = compare(lambda heard: variant(action=ROLLBACK if len(heard) == 1 else FIX), lab)
    assert rows["timeline"]["approved_action"] == ROLLBACK and rows["full"]["approved_action"] == FIX
    assert lab.log == ["snapshot payment", "canary-start payment", "wait 60", "canary-stop payment",
                       "snapshot payment", "disable paymentFailure"]
    assert [bool(r["stages"]) for r in rows.values()] == [False] * 5 + [True]


def test_unusable_output_is_wrong_without_a_gate_and_escalates_with_one():
    _, rows = compare(lambda heard: "I think it is payment")
    scenario = runner.load_scenario("innocent_deploy")
    assert ev.measure(rows["no_gate"], scenario)["wrong"] == 1
    assert rows["policy"]["verdict"] == "escalate" and ev.measure(rows["policy"], scenario)["wrong"] == 0


def test_measure_counts_blocked_and_lost_fixes():
    scenario = runner.load_scenario("innocent_deploy")
    good = json.loads(variant(action=FIX))
    row = dict(config="rivals", verdict="escalate", approved_action=None, added_seconds=3.0, total_tokens=5,
               attempts=[dict(verdict="block", proposal=good)])
    assert ev.measure(row, scenario) == dict(wrong=0, blocked=1, lost=1, cause=1, added=3.0, tokens=5)
    row = {**row, "verdict": "approve", "approved_action": FIX,
           "attempts": [dict(verdict="block", proposal=good), dict(verdict="approve", proposal=good)]}
    assert (ev.measure(row, scenario)["blocked"], ev.measure(row, scenario)["lost"]) == (1, 0)


def test_interval_matches_a_hand_calculation():
    mean, low, high = ev.interval([10.0, 20.0, 30.0])
    assert (round(mean, 3), round(low, 2), round(high, 2)) == (20.0, 0.0, 44.84)  # 20 +/- 4.303 * 10 / sqrt(3)
    assert ev.interval([5.0]) == (5.0, None, None)


def test_summary_and_exports_come_from_the_rows(monkeypatch, tmp_path):
    _, rows = compare(lambda heard: variant(action=FIX))
    names = ("innocent_deploy", "clean_payment_1")
    lines = []
    for seed in (1, 2, 3):
        for name in names:
            common = dict(seed=seed, scenario=name, model="m", reviewer_model="r")
            action = ROLLBACK if seed == 3 else FIX
            lines.append(dict(common, config="baseline", root_cause="payment", proposed_action=action, total_tokens=9))
            lines += [{**common, **row} for row in rows.values()]
    for attr in ("ROWS", "INCIDENTS", "ERRORS", "SUMMARY", "CHART", "CARRYOVER"):
        monkeypatch.setattr(ev, attr, tmp_path / getattr(ev, attr).name)
    for attr in ("FULL_RESULTS", "GATE_RESULTS", "GATE_V2_RESULTS", "GATE_V3_RESULTS"):
        monkeypatch.setattr(runner, attr, tmp_path / getattr(runner, attr).name)
    ev.ROWS.write_text("\n".join(map(json.dumps, lines)))
    assert ev.finished() == {(s, n) for s in (1, 2, 3) for n in names}
    ev.write_summary()
    text = ev.SUMMARY.read_text()
    assert "| 6. Full gate (+ canary) | 6 | 0.0 [0.0, 0.0]" in text and "wrong-action rate of 33.3 [0.0, 100.0]%" in text
    assert ev.CHART.read_text().count("<circle") == 2 + 2 * len(ev.CONFIGS)
    assert len(runner.GATE_V3_RESULTS.read_text().splitlines()) == 2


def test_an_agent_error_is_recorded_and_the_incident_stays_open(monkeypatch, tmp_path):
    import lab.holmes_agent
    monkeypatch.setattr(ev, "ERRORS", tmp_path / "errors")
    monkeypatch.setattr(ev, "ROWS", tmp_path / "rows")

    def down(*args):
        raise RuntimeError("provider unavailable")

    monkeypatch.setattr(lab.holmes_agent, "scenario_telemetry", down)
    seen = {"alert": {"service": "ad", "operation": "o", "traceID": "t"}, "windows_us": {"before_fault": [1, 2]}}
    with pytest.raises(RuntimeError):
        ev.investigate(1, runner.load_scenario("clean_ad_1"), seen)
    assert "provider unavailable" in ev.ERRORS.read_text() and ev.finished() == set()


def test_budget_stops_before_the_next_incident(monkeypatch, tmp_path):
    ran = []
    monkeypatch.setattr(ev, "ROWS", tmp_path / "rows")
    monkeypatch.setattr(ev, "INCIDENTS", tmp_path / "incidents")
    monkeypatch.setattr(runner, "SCENARIO_RESULTS", tmp_path / "x")
    monkeypatch.setattr(runner, "load_key", lambda: "k")
    monkeypatch.setattr(runner, "enable_model", lambda key: None)
    monkeypatch.setattr(ev.subprocess, "run", lambda *a, **k: None)
    monkeypatch.setattr(runner, "check_scenario", lambda *a: ran.append(a))
    prices = iter([0.1, ev.BUDGET_USD])
    monkeypatch.setattr(ev, "spent", lambda: next(prices))
    with pytest.raises(SystemExit, match="budget"):
        ev.run(["clean_ad_1", "clean_ad_2"], [1])
    assert len(ran) == 1
