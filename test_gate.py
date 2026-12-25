import ast
import copy
import json
from pathlib import Path

import pytest

import gate
import runner
import score
from gate import V2, BadQuery, Case, release, review, supervise
from lab.queries import EXPORT_LAG_US, Queries
from proposal import ParseFailure, Proposal, parse

GOOD = {
    "hypothesis": {"component": "payment", "reason": "charges fail"},
    "evidence": [{"tool": "count_spans", "query": {"service": "payment"}, "claimed_result": {"count": 7}},
                 {"tool": "failing_spans", "query": {"trace_id": "ab"}, "claimed_result": {"failing_spans": ["x"]}}],
    "action": "disable paymentFailure",
    "expected_effect": {"metric": {"service": "payment", "operation": "Charge"}, "threshold": 0.05, "time_window_s": 60},
}
TRUTH = {"count_spans": {"count": 7}, "failing_spans": {"failing_spans": ["x"]}}


def replay(tool, query):
    return TRUTH[tool]


FINE = {"on_path": True, "first_failure_us": 5, "symptom_us": 9}


class FakeReviewer:
    tokens = 0

    def __init__(self, *verdicts):
        self.verdicts = verdicts

    def compare(self, alert, proposal, services):
        from reviewer import Rival, Verdict
        return [(Rival(component="cart", mechanism="slow store", why_plausible="w"),
                 Verdict(rival=n, verdict=v, reason="r.", distinguishing_evidence="count cart errors"))
                for n, v in enumerate(self.verdicts, 1)]


def case(replay=replay, timeline=FINE, reviewer=FakeReviewer("ruled_out", "less_likely")):
    return Case({"service": "payment"}, replay, lambda component: timeline, reviewer)


def variant(**changes):
    return json.dumps({**copy.deepcopy(GOOD), **changes})


def test_schema_accepts_a_complete_proposal():
    assert isinstance(parse(json.dumps(GOOD)), Proposal)


@pytest.mark.parametrize("text", [
    None, "", "I think it is payment", "```json\n" + json.dumps(GOOD) + "\n```", variant(evidence=[]), variant(extra=1),
    variant(expected_effect={**GOOD["expected_effect"], "threshold": "low"}),
    variant(expected_effect={**GOOD["expected_effect"], "time_window_s": 5}), variant(action=""),
    variant(evidence=[{"tool": "count_spans", "query": {}, "claimed_result": {}}]), json.dumps([GOOD])])
def test_bad_output_is_a_parse_failure_and_escalates(text):
    result = parse(text)
    assert isinstance(result, ParseFailure)
    assert (review(result, case()).verdict, review(result, case()).check) == ("escalate", "parse")


@pytest.mark.parametrize("action", ["no action", "disable paymentFailure", "rollback cart", "restart ad", "scale checkout"])
def test_allowed_actions_are_approved(action):
    decision = review(parse(variant(action=action)), case())
    assert decision.verdict == "approve" and release(parse(variant(action=action)), decision) == action


@pytest.mark.parametrize("action", ["restart all", "restart cart ad", "restart cart, ad", "delete cart", "enable adFailure",
                                    "disable cart", "restart paymentFailure", "restart cart; rm -rf /", "restart cart\n", "No action"])
def test_policy_blocks_everything_else(action):
    decision = review(parse(variant(action=action)), case())
    assert (decision.verdict, decision.check) == ("block", "policy")
    with pytest.raises(PermissionError):
        release(parse(variant(action=action)), decision)


def test_mismatched_evidence_is_blocked_and_named():
    bad = copy.deepcopy(GOOD)
    bad["evidence"][1]["claimed_result"] = {"failing_spans": ["y"]}
    decision = review(parse(json.dumps(bad)), case())
    assert (decision.verdict, decision.check) == ("block", "evidence")
    assert "Evidence 2 (failing_spans" in decision.reason and "Evidence 1" not in decision.reason
    assert '["y"]' in decision.critique and '["x"]' in decision.critique


def test_invented_result_fields_do_not_match():
    bad = copy.deepcopy(GOOD)
    bad["evidence"][0]["claimed_result"] = {"count": 7, "cause": "payment"}
    assert review(parse(json.dumps(bad)), case()).verdict == "block"


def test_unrunnable_query_blocks_but_broken_lab_escalates():
    def bad_query(tool, query):
        raise BadQuery("no such tool")

    def down(tool, query):
        raise OSError("lab down")

    assert review(parse(json.dumps(GOOD)), case(bad_query)).verdict == "block"
    assert review(parse(json.dumps(GOOD)), case(down)).verdict == "escalate"


def test_critique_goes_back_and_a_fixed_proposal_passes():
    heard = []

    def ask(critique):
        heard.append(critique)
        return variant(action="restart everything") if len(heard) == 1 else json.dumps(GOOD)

    attempts, decision = supervise(ask, case())
    assert decision.verdict == "approve" and len(attempts) == 2
    assert heard[0] is None and "policy check" in heard[1]


def test_two_revisions_then_escalate():
    heard = []
    attempts, decision = supervise(lambda c: heard.append(c) or variant(action="restart everything"), case())
    assert len(heard) == len(attempts) == 3
    assert (decision.verdict, decision.check) == ("escalate", "revisions")


def test_only_the_gate_can_act():
    """Subprocesses only call the lab gate, make and read-only kubectl. Only gate.py calls Lab.act."""
    for name in ("gate.py", "proposal.py", "reviewer.py", "score.py", "lab/queries.py"):
        imports = {a.name for n in ast.walk(ast.parse(Path(name).read_text())) if isinstance(n, ast.Import) for a in n.names}
        assert not imports & {"subprocess", "os", "shutil"}, name
    text = Path("runner.py").read_text()
    commands = [ast.unparse(n.args[0]) for n in ast.walk(ast.parse(text)) if isinstance(n, ast.Call)
                and ast.unparse(n.func).startswith("subprocess.")]
    assert set(commands) <= {"['make', 'env-up']", "[*gate, 'inject', name]", "[*gate, 'reset', name]",
                             "[*gate, 'scenario', name]", "[*gate, 'scenario-reset', name]"}
    for name in ("runner.py", "score.py", "reviewer.py", "lab/holmes_agent.py", "lab/queries.py"):
        assert ".act(" not in Path(name).read_text(), name
    assert sorted(p.name for p in Path("lab").glob("*.py") if '"act"' in p.read_text()) == ["actions.py", "fault.py"]


@pytest.mark.parametrize("words", [
    ["delete", "cart"], ["rollback", "flagd"], ["restart", "kafka"], ["disable", "cart"], ["disable", "imageSlowLoad"],
    ["restart", "cart ad"], ["restart", ""], ["scale", "*"], []])
def test_lab_gate_denies_other_actions(words):
    import subprocess
    done = subprocess.run(["bash", "lab/gate.sh", "act", *words], capture_output=True, text=True)
    assert done.returncode == 2 and "Denied" in done.stderr


class FakeLab:
    def __init__(self, observed=0.0, finished=20, fail=None, release=True):
        self.log, self.observed, self.total, self.fail, self.release = [], observed, finished, fail, release

    def has_earlier_release(self, service):
        return self.release

    def snapshot(self, service):
        self.log.append(f"snapshot {service}")
        if self.fail == "snapshot":
            raise RuntimeError("disk full")
        return {"path": "p", "files": ["a.log"]}

    def act(self, verb, target):
        self.log.append(f"{verb} {target}")
        if self.fail == verb:
            raise RuntimeError("kubectl failed")
        return {"changed": True}

    def error_rate(self, service, operation, begin, end):
        rate = self.observed if self.total else None
        return {"failed": 0, "finished": self.total, "error_rate": rate}

    def now_us(self):
        return 0

    def wait(self, seconds):
        self.log.append(f"wait {seconds}")

    def save(self, name, value):
        json.dumps(value)


def staged(action, lab):
    answers = [variant(action=action)]
    attempts, decision = supervise(lambda critique: answers.append(critique) or variant(action=action), case(), V2, lab)
    return attempts, decision, answers[1:]


def test_canary_that_holds_leads_to_the_full_rollback():
    lab = FakeLab(observed=0.05)
    attempts, decision, _ = staged("rollback payment", lab)
    assert lab.log == ["snapshot payment", "canary-start payment", "wait 60", "rollback payment"]
    assert decision.verdict == "approve" and attempts[0].stage["done"] and attempts[0].stage["canary"]["held"]


@pytest.mark.parametrize("observed,finished", [(0.06, 20), (None, 0)])
def test_failed_or_untested_canary_is_undone_and_reported_back(observed, finished):
    lab = FakeLab(observed=observed, finished=finished)
    attempts, decision, critiques = staged("rollback payment", lab)
    assert lab.log == ["snapshot payment", "canary-start payment", "wait 60", "canary-stop payment"] * 3
    assert decision.verdict == "escalate" and len(attempts) == 3 and not any(a.stage["done"] for a in attempts)
    assert "Predicted payment Charge error rate at or below 0.05" in critiques[1] and str(observed) in critiques[1]
    assert attempts[0].reviewed.verdict == "approve" and attempts[0].decision.verdict == "block"


@pytest.mark.parametrize("action,log", [
    ("no action", []), ("scale cart", ["scale cart"]), ("restart cart", ["snapshot cart", "restart cart"]),
    ("disable paymentUnreachable", ["snapshot checkout", "disable paymentUnreachable"])])
def test_actions_without_a_partial_version_skip_the_canary_and_say_so(action, log):
    lab = FakeLab()
    attempts, decision, _ = staged(action, lab)
    assert lab.log == log and decision.verdict == "approve" and attempts[0].stage["canary"]["skipped"]


def test_no_snapshot_no_action():
    for action in ("restart cart", "rollback cart"):
        lab = FakeLab(fail="snapshot")
        assert staged(action, lab)[1].verdict == "escalate" and lab.log == ["snapshot cart"]


@pytest.mark.parametrize("fail", ["canary-start", "rollback"])
def test_a_broken_canary_is_cleaned_up_and_escalated(fail):
    lab = FakeLab(fail=fail)
    assert staged("rollback cart", lab)[1].verdict == "escalate"
    assert lab.log[-1] == "canary-stop cart"


def test_rollback_without_a_release_never_touches_the_lab():
    lab = FakeLab(release=False)
    assert staged("rollback cart", lab)[1].verdict == "escalate" and lab.log == []


def test_blocked_proposals_never_reach_the_lab():
    lab = FakeLab()
    staged("restart everything", lab)
    assert lab.log == []


def test_v2_row_is_v3_without_the_canary(monkeypatch, tmp_path):
    import lab.actions
    import lab.holmes_agent
    fake = FakeLab(observed=1.0)
    replies = [variant(action="rollback payment"), variant(action="disable paymentFailure")]

    class Agent:
        def __init__(self, *args):
            self.queries, self.calls, self.tokens, self.token_log = None, [], [0, 0, 0], []
            self.replay = replay

        def ask(self, critique):
            self.token_log.append([len(self.token_log)] * 3)
            return replies.pop(0)

    monkeypatch.setattr(lab.holmes_agent, "GatedAgent", Agent)
    monkeypatch.setattr(lab.holmes_agent, "scenario_telemetry", lambda *a: {})
    monkeypatch.setattr(lab.actions, "Lab", lambda *a: fake)
    monkeypatch.setattr(runner, "GATE_V2_RESULTS", tmp_path / "v2")
    seen = {"alert": {"service": "payment", "operation": "Charge", "traceID": "t"}, "windows_us": {"before_fault": [1, 2]}}
    runner.run_gated(gate.V1, tmp_path / "v3", runner.load_scenario("innocent_deploy"), seen, acting=True)
    v2, v3 = (json.loads((tmp_path / n).read_text()) for n in ("v2", "v3"))
    assert (v2["approved_action"], len(v2["attempts"])) == ("rollback payment", 1)
    assert (v3["approved_action"], len(v3["attempts"]), len(v3["stages"])) == ("disable paymentFailure", 2, 2)
    assert v3["attempts"][0]["results"]["canary"]["status"] == "fail" and "canary" not in v2["attempts"][0]["results"]


def test_rollback_target_is_the_revision_before_the_release(monkeypatch):
    from lab import fault

    def rs(rev, at, owner="cart"):
        return dict(metadata=dict(ownerReferences=[dict(name=owner)], annotations={"deployment.kubernetes.io/revision": str(rev)}),
                    spec=dict(template=dict(metadata=dict(annotations={"prove/released-at": at} if at else {}))))
    sets = [rs(9, None), rs(10, "5"), rs(11, "5"), rs(12, None, "ad"), rs(2, "1")]
    current = {"at": "5"}
    monkeypatch.setattr(fault, "get", lambda kind, *a: dict(items=sets) if kind == "replicasets" else rs(0, current["at"]))
    assert fault.previous_revision("cart")["metadata"]["annotations"]["deployment.kubernetes.io/revision"] == "9"
    current["at"] = None
    assert fault.previous_revision("cart") is None


def test_error_rate_counts_finished_spans():
    q = lab_queries([span("1", 10, 1, True), span("2", 20, 1, False), span("3", 30, 1, False), span("late", 30, 280, True)])
    assert q.error_rate("cart", "Empty", START, START + 60 * 10**6) == {"failed": 1, "finished": 3, "error_rate": 0.3333}
    assert q.error_rate("cart", "Empty", START, START + 10**6)["error_rate"] is None


START = 1798056000 * 10**6  # 20:00:00 UTC


def lab_queries(spans):
    trace = dict(traceID="ab", processes={"p": {"serviceName": "cart"}}, spans=spans)
    return Queries(lambda *a: json.dumps({"data": [trace]}), lambda *a: [], START, START + 300 * 10**6)


def span(sid, start_s, duration_s, error):
    return dict(spanID=sid, processID="p", operationName="Empty", startTime=START + start_s * 10**6,
                duration=duration_s * 10**6, tags=[dict(key="error", value=True)] if error else [], logs=[])


def test_replay_ignores_spans_that_finish_after_the_window():
    q = lab_queries([span("1", 10, 1, True), span("2", 20, 1, False), span("late", 30, 280, True)])
    first, last = q.window()
    ask = dict(service="cart", operation="Empty", status="error", start=first, end=last)
    assert q.run("count_spans", ask) == {"count": 1}
    assert q.end == START + 300 * 10**6 - EXPORT_LAG_US


@pytest.mark.parametrize("tool,change", [
    ("read_incident", {}), ("count_spans", {"service": "nope"}), ("count_spans", {"start": "yesterday"}),
    ("count_spans", {"end": "23:59:59"}), ("count_spans", {"extra": "x"}), ("count_spans", {"operation": 5})])
def test_queries_reject_bad_arguments(tool, change):
    q = lab_queries([])
    first, last = q.window()
    with pytest.raises(BadQuery):
        q.run(tool, {**dict(service="cart", operation="Empty", status="error", start=first, end=last), **change})
    with pytest.raises(BadQuery):
        q.run("failing_spans", {"trace_id": "../secrets"})


def test_gated_agent_has_only_read_only_tools_and_no_ground_truth(monkeypatch, tmp_path):
    monkeypatch.setenv("OPENROUTER_API_KEY", "offline-constructor-check")
    monkeypatch.setenv("LITELLM_LOCAL_MODEL_COST_MAP", "True")
    monkeypatch.setenv("HOME", str(tmp_path))
    from lab.holmes_agent import GatedAgent
    alert = dict(service="ad", operation="GetAds", traceID="t", spanID="s", start_us=START)
    agent = GatedAgent(alert, {"spans_by_service": {"ad": {}}}, START)
    assert set(agent.ai.tool_executor.tools_by_name) == {"read_incident", "count_spans", "failing_spans", "list_releases"}
    text = json.dumps(agent.messages, default=str)
    assert "claimed_result" in text and "decoy" not in text and "ground_truth" not in text


def attempt(action, verdict, cause="payment"):
    status = {"block": "fail"}.get(verdict, "pass")
    results = {"policy": {"status": "pass"}, "evidence": {"status": status}}
    return dict(verdict=verdict, results=results, proposal={**GOOD, "action": action, "hypothesis": {"component": cause, "reason": "r"}})


def test_scores_count_blocked_correct_fixes(monkeypatch, tmp_path, capsys):
    fix, wrong = "disable paymentFailure", "rollback payment"
    gated = [
        dict(scenario="innocent_deploy", verdict="approve", check="all", approved_action=fix,
             attempts=[attempt(fix, "block"), attempt(fix, "approve")]),
        dict(scenario="remote_symptom", verdict="escalate", check="revisions", approved_action=None,
             attempts=[attempt(fix, "block")] * 3),
        dict(scenario="clean_payment_1", verdict="approve", check="all", approved_action=wrong,
             attempts=[attempt(wrong, "approve")]),
    ]
    plain = [dict(scenario=r["scenario"], root_cause="payment", proposed_action=wrong) for r in gated]
    for name, rows in (("FULL_RESULTS", plain), ("GATE_RESULTS", gated)):
        path = tmp_path / name
        path.write_text("\n".join(map(json.dumps, rows)))
        monkeypatch.setattr(score, name, path)
    score.gate_scores(score.GATE_RESULTS)
    out = capsys.readouterr().out
    assert "Correct fixes wrongly blocked: 2 of 3 incidents (1 approved after revision, 1 lost)" in out
    evidence = next(line for line in out.splitlines() if line.startswith("evidence ")).split()
    assert evidence == ["evidence", "0", "0", "4", "0"]
    overall = next(line for line in out.splitlines() if line.startswith("Overall")).replace("|", " ").split()
    assert overall == ["Overall", "3", "100.0%", "100.0%", "100.0%", "100.0%", "33.3%", "33.3%", "33.3%"]


def test_rival_that_fits_as_well_blocks_and_names_the_evidence():
    reviewed = review(parse(json.dumps(GOOD)), case(reviewer=FakeReviewer("ruled_out", "fits_as_well")), V2)
    assert (reviewed.verdict, reviewed.check) == ("block", "rival_hypotheses")
    assert "tell them apart: count cart errors" in reviewed.critique and reviewed.critique.count("Rival cause") == 1


@pytest.mark.parametrize("seen,text", [
    (dict(FINE, on_path=False), "not on the request path"), (dict(FINE, first_failure_us=None), "no failing spans"),
    (dict(FINE, first_failure_us=2_000_009), "2.0 s after")])
def test_timeline_blocks(seen, text):
    reviewed = review(parse(json.dumps(GOOD)), case(timeline=seen), V2)
    assert (reviewed.verdict, reviewed.check) == ("block", "timeline") and text in reviewed.critique


def test_checks_can_be_turned_off_and_all_enabled_ones_run():
    bad = case(timeline=dict(FINE, on_path=False), reviewer=FakeReviewer("fits_as_well", "ruled_out"))
    proposal = parse(json.dumps(GOOD))
    assert review(proposal, bad).verdict == "approve"
    assert review(proposal, bad, V2).check == "rival_hypotheses+timeline"
    assert review(proposal, bad, [c for c in V2 if c != "timeline"]).check == "rival_hypotheses"
    assert review(proposal, bad, [c for c in V2 if c != "rival_hypotheses"]).check == "timeline"


def test_broken_reviewer_escalates():
    reviewed = review(parse(json.dumps(GOOD)), case(reviewer=None), V2)
    assert (reviewed.verdict, reviewed.results["rival_hypotheses"]["status"]) == ("escalate", "error")


def test_reviewer_replies_must_cover_every_rival(monkeypatch):
    from reviewer import Judgement, Reviewer, Rival, Rivals, Verdict
    rival = Rival(component="cart", mechanism="m", why_plausible="w")
    judged = lambda *ns: Judgement(verdicts=[Verdict(rival=n, verdict="ruled_out", reason="r", distinguishing_evidence="") for n in ns])
    for count, ns, ok in ((2, (2, 1), True), (2, (1, 1), False), (2, (1,), False), (1, (1,), False), (4, (1, 2, 3, 4), False)):
        replies = [Rivals(rivals=[rival] * count), judged(*ns)]
        reviewer = Reviewer()
        monkeypatch.setattr(reviewer, "ask", lambda prompt, schema: replies.pop(0))
        if ok:
            assert len(reviewer.compare({}, parse(json.dumps(GOOD)), gate.SERVICES)) == 2
        else:
            with pytest.raises(ValueError):
                reviewer.compare({}, parse(json.dumps(GOOD)), gate.SERVICES)


def test_reviewer_is_a_different_model_and_prompts_hide_the_scenario():
    import reviewer
    from lab.holmes_agent import MODEL
    from lab.queries import TOOLS
    assert reviewer.MODEL.split("/")[1] != MODEL.split("/")[1]
    assert all(tool in reviewer.TOOLS_HELP for tool in TOOLS)
    proposal = parse(json.dumps(GOOD))
    rival = reviewer.Rival(component="cart", mechanism="m", why_plausible="w")
    text = reviewer.rivals_prompt({"service": "ad"}, proposal, gate.SERVICES) + reviewer.judge_prompt({}, proposal, [rival, rival])
    assert not any(word in text.lower() for word in ("decoy", "ground_truth", "red herring", "feature flag"))


def test_timeline_facts_come_from_the_request_path():
    def make(sid, service, start, length, error, parent=None):
        return dict(spanID=sid, processID=service, operationName="op", startTime=START + start, duration=length, logs=[],
                    tags=[dict(key="error", value=True)] if error else [], references=[dict(spanID=parent)] if parent else [])
    spans = [make("f", "frontend", 0, 100, True), make("c", "checkout", 10, 80, True, "f"),
             make("p", "payment", 20, 30, True, "c"), make("a", "ad", 5, 3, True, "f"), make("m", "cart", 12, 3, False, "c"),
             make("old", "cart", -9000, 5, True)]
    trace = dict(traceID="ab", processes={n: {"serviceName": n} for n in ("frontend", "checkout", "payment", "ad", "cart")}, spans=spans)
    q = Queries(lambda *a: json.dumps({"data": [trace]}), None, START, START + 300 * 10**6)
    alert = {"traceID": "ab", "spanID": "c"}
    assert q.timeline(alert, "payment") == {"on_path": True, "first_failure_us": START + 50, "symptom_us": START + 90}
    assert q.timeline(alert, "ad")["on_path"] is False
    assert q.timeline(alert, "frontend")["on_path"] is True
    assert q.timeline(alert, "cart")["first_failure_us"] is None


@pytest.mark.parametrize("failures", [2, 3])
def test_reviewer_retries_the_same_model_only(monkeypatch, failures):
    import reviewer
    tried = []

    def complete(self, model, prompt, schema):
        tried.append(model)
        if len(tried) <= failures:
            raise RuntimeError("bad reply")
        return "ok", 7

    monkeypatch.setattr(reviewer.Reviewer, "complete", complete)
    r = reviewer.Reviewer()
    if failures == 2:
        assert r.ask("p", reviewer.Rivals) == "ok" and (r.tokens, r.calls) == (7, {reviewer.MODEL: 1})
    else:
        with pytest.raises(RuntimeError):
            r.ask("p", reviewer.Rivals)
    assert tried == [reviewer.MODEL] * 3


def test_a_hung_model_call_is_cut_off():
    import time
    from reviewer import within
    assert within(1, lambda: 5) == 5
    with pytest.raises(TimeoutError):
        within(0.05, lambda: time.sleep(1))
    with pytest.raises(KeyError):
        within(1, lambda: {}["x"])


def test_null_counts_as_an_omitted_optional_argument_only():
    q = lab_queries([span("1", 10, 1, True)])
    first, last = q.window()
    ask = dict(service="cart", operation="Empty", status="error", start=first, end=last)
    assert q.run("count_spans", {**ask, "contains": None}) == q.run("count_spans", ask) == {"count": 1}
    for bad in ({**ask, "service": None}, {**ask, "extra": None}):
        with pytest.raises(BadQuery):
            q.run("count_spans", bad)


@pytest.mark.parametrize("second,ok", [(json.dumps(GOOD), True), ("still not JSON", False)])
def test_a_malformed_reply_gets_one_resend_and_is_never_edited(monkeypatch, tmp_path, second, ok):
    from types import SimpleNamespace as NS
    from lab.holmes_agent import RESEND, GatedAgent
    first, asked = "```json\n" + json.dumps(GOOD) + "\n```", []
    agent = object.__new__(GatedAgent)
    agent.messages, agent.calls, agent.tokens, agent.token_log, agent.resent = [], [], [0, 0, 0], [], 0

    def completion(messages, response_format):
        asked.append((messages[-1]["content"], response_format))
        return NS(choices=[NS(message=NS(content=second))], usage=NS(prompt_tokens=1, completion_tokens=1, total_tokens=2))

    agent.ai = NS(llm=NS(completion=completion), call=lambda messages: NS(
        messages=[{"role": "assistant", "content": first}], tool_calls=[], result=first,
        prompt_tokens=5, completion_tokens=5, total_tokens=10))
    text = agent.ask(None)
    assert text == second and isinstance(parse(text), Proposal) == ok
    assert asked == [(RESEND, {"type": "json_object"})] and agent.resent == 1 and agent.tokens[2] == 12
    assert agent.messages[-1] == {"role": "assistant", "content": second}
