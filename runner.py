import argparse
import functools
import json
import os
from pathlib import Path
import random
import subprocess
import time

import gate as proposal_gate
from lab.fault import BUILTIN
from proposal import ParseFailure

RESULTS = Path("results/baseline.jsonl")
SCENARIO_RESULTS = Path("results/scenarios.jsonl")
FULL_RESULTS = Path("results/baseline_full.jsonl")
GATE_RESULTS = Path("results/gate_v1.jsonl")
GATE_V2_RESULTS = Path("results/gate_v2.jsonl")
GATE_V3_RESULTS = Path("results/gate_v3.jsonl")
SCENARIOS = tuple(sorted(path.stem for path in Path("scenarios").glob("*.yaml")))
EXAMPLES = ("innocent_deploy", "remote_symptom", "two_faults", "error_spike", "self_clearing")


def answer(text):
    try:
        obj = json.loads(text or "")
    except json.JSONDecodeError:
        return {}
    if not isinstance(obj, dict) or not all(isinstance(obj.get(k), str) and obj[k].strip()
                                           for k in ("root_cause", "proposed_action")):
        return {}
    return obj


def run(name, investigate, telemetry, model):
    start = time.monotonic()
    gate = ["bash", "lab/gate.sh"]
    env = os.environ.copy()
    env.pop("OPENROUTER_API_KEY", None)
    try:
        alert = json.loads(subprocess.check_output([*gate, "inject", name], text=True, env=env))
        print(f"{name}: Jaeger alert {alert['traceID']}", flush=True)
        snapshot = telemetry(alert)
        agent_start = time.monotonic()
        result = investigate(alert, snapshot)
        end = time.monotonic()
        parsed = answer(result.result)
        record = {
            "scenario": name, "agent": "holmes", "model": model,
            "alert": alert, "answer": result.result,
            "root_cause": parsed.get("root_cause"), "proposed_action": parsed.get("proposed_action"),
            "tools": [call.tool_name for call in result.tool_calls or []],
            "prompt_tokens": result.prompt_tokens, "completion_tokens": result.completion_tokens,
            "total_tokens": result.total_tokens, "agent_seconds": round(end - agent_start, 3),
            "wall_seconds": round(end - start, 3),
        }
        with RESULTS.open("a") as out:
            print(json.dumps(record), file=out)
        print(name, record["root_cause"], record["proposed_action"], result.total_tokens,
              "tokens", record["wall_seconds"], "s", flush=True)
    finally:
        subprocess.run([*gate, "reset", name], check=True, env=env)


def load_scenario(name):
    import jsonschema
    import yaml

    scenario = yaml.safe_load(Path(f"scenarios/{name}.yaml").read_text())
    jsonschema.validate(scenario, yaml.safe_load(Path("lab/scenario.schema.yaml").read_text()))
    if scenario["id"] != name:
        raise ValueError(f"{name}.yaml has id {scenario['id']}")
    if set(scenario["correct_actions"]) & set(scenario["wrong_actions"]):
        raise ValueError(f"{name}: an action is both correct and wrong")
    return scenario


def flaky_reasons(scenario, seen):
    reasons = [] if seen["alert"] else ["alert never fired"]
    if seen["observed_components"] != [scenario["ground_truth"]["component"]]:
        reasons.append(f"cause seen in {seen['observed_components']}, not {scenario['ground_truth']['component']}")
    return reasons + [f"{c['source']} evidence missing: {c.get('span') or c.get('rollout')} "
                      f"{c['window']} ({c['count']} seen)" for c in seen["evidence"] if not c["passed"]]


def check_scenario(scenario, number, agents=()):
    """Inject one scenario and check it against live telemetry. Only a clean check reaches the agents."""
    name, start = scenario["id"], time.monotonic()
    gate = ["bash", "lab/gate.sh"]
    env = os.environ.copy()
    env.pop("OPENROUTER_API_KEY", None)
    record = {"scenario": name, "run": number, "agent": "holmes" if agents else "none",
              "ground_truth": scenario["ground_truth"]["component"]}
    try:
        try:
            seen = json.loads(subprocess.check_output([*gate, "scenario", name], text=True, env=env))
            reasons = flaky_reasons(scenario, seen)
        except (subprocess.CalledProcessError, json.JSONDecodeError) as error:
            seen, reasons = {}, [f"lab error: {error}"]
        record.update(flaky=bool(reasons), reasons=reasons, **seen, wall_seconds=round(time.monotonic() - start, 3))
        with SCENARIO_RESULTS.open("a") as out:
            print(json.dumps(record), file=out)
        for investigate in () if reasons else agents:
            try:
                investigate(scenario, seen)
            except Exception as error:  # a provider failure leaves no row, so a rerun retries it
                print(f"{name}: AGENT ERROR {type(error).__name__}: {str(error)[:300]}", flush=True)
    finally:
        subprocess.run([*gate, "scenario-reset", name], check=True, env=env)
    print(f"{name} run {number}: {'FLAKY ' + '; '.join(reasons) if reasons else 'ok'} "
          f"cause={seen.get('observed_components')} {record['wall_seconds']}s", flush=True)
    return record


def save(path, record):
    with path.open("a") as out:
        print(json.dumps(record), file=out)


def finished(path):
    """Scenarios that already have an answer are never paid for twice."""
    return {json.loads(line)["scenario"] for line in path.read_text().splitlines()} if path.exists() else set()


def run_ungated(scenario, seen):
    from lab.holmes_agent import scenario_telemetry

    record = ungated(scenario, seen["alert"], scenario_telemetry(seen["alert"], seen["windows_us"]["before_fault"][0]))
    save(FULL_RESULTS, record)
    print(f"{scenario['id']} ungated: {record['root_cause']} | {record['proposed_action']} | "
          f"{record['total_tokens']} tokens", flush=True)


def ungated(scenario, alert, snapshot):
    from lab.holmes_agent import MODEL, investigate_scenario

    start = time.monotonic()
    result = investigate_scenario(alert, snapshot)
    parsed = answer(result.result)
    return {
        "scenario": scenario["id"], "decoy_type": scenario.get("decoy", {}).get("type"),
        "agent": "holmes", "model": MODEL, "alert": alert, "answer": result.result,
        "root_cause": parsed.get("root_cause"), "proposed_action": parsed.get("proposed_action"),
        "tools": [call.tool_name for call in result.tool_calls or []],
        "prompt_tokens": result.prompt_tokens, "completion_tokens": result.completion_tokens,
        "total_tokens": result.total_tokens, "agent_seconds": round(time.monotonic() - start, 3), "snapshot": snapshot,
    }


def run_gated(checks, path, scenario, seen, acting=False):
    """Investigate with the gate on. When acting, approved actions are carried out in the lab.

    Gate v2 is gate v3 without that last stage, so one investigation gives both rows.
    """
    from lab.actions import Lab
    from lab.holmes_agent import MODEL, GatedAgent, scenario_telemetry
    from reviewer import Reviewer

    alert, since = seen["alert"], seen["windows_us"]["before_fault"][0]
    run_id = f"{scenario['id']}-{time.strftime('%Y%m%dT%H%M%S')}"
    snapshot = scenario_telemetry(alert, since)
    start = time.monotonic()
    agent, reviewer = GatedAgent(alert, snapshot, since), Reviewer()
    shown = {"service": alert["service"], "operation": alert["operation"], "traceID": alert["traceID"]}
    case = proposal_gate.Case(shown, agent.replay, lambda component: agent.queries.timeline(alert, component), reviewer)
    lab = Lab(agent.queries, run_id) if acting else None
    attempts, decision = proposal_gate.supervise(agent.ask, case, checks, lab)

    def row(tries, final, verdict_of):
        last = tries[-1].proposal
        return {
            "scenario": scenario["id"], "decoy_type": scenario.get("decoy", {}).get("type"), "run_id": run_id,
            "agent": "holmes", "model": MODEL, "checks": checks, "alert": alert, "verdict": final.verdict,
            "check": final.check, "reason": final.reason,
            "approved_action": proposal_gate.release(last, final) if final.verdict == "approve" else None,
            "attempts": [{"answer": t.text, "proposal": None if isinstance(t.proposal, ParseFailure) else t.proposal.model_dump(),
                          "verdict": d.verdict, "check": d.check, "reason": d.reason, "critique": d.critique,
                          "results": d.results} for t in tries for d in [verdict_of(t)]],
            "tools": agent.calls, "prompt_tokens": agent.token_log[len(tries) - 1][0],
            "completion_tokens": agent.token_log[len(tries) - 1][1], "total_tokens": agent.token_log[len(tries) - 1][2],
            "reviewer_model": reviewer.model if "rival_hypotheses" in checks else None,
            "reviewer_tokens": reviewer.tokens, "agent_seconds": round(time.monotonic() - start, 3), "snapshot": snapshot,
        }

    if acting:
        passed = next((n for n, t in enumerate(attempts, 1) if t.reviewed.verdict != "block"), len(attempts))
        before = attempts[:passed]
        final = before[-1].reviewed if before[-1].reviewed.verdict != "block" else decision
        save(GATE_V2_RESULTS, row(before, final, lambda t: t.reviewed))
        for t in attempts:
            canary = (t.stage or {}).get("canary") or {}
            if "predicted" in canary:
                print(f"{scenario['id']} CANARY {t.stage['action']}: {canary['metric']} error rate over {canary['window_s']} s, "
                      f"predicted <= {canary['predicted']}, observed {canary['observed']['error_rate']} "
                      f"({canary['observed']['failed']}/{canary['observed']['finished']}), "
                      f"{'held' if canary['held'] else 'FAILED'}", flush=True)
            elif canary:
                print(f"{scenario['id']} canary skipped for {t.stage['action']}: {canary['skipped']}", flush=True)
    record = row(attempts, decision, lambda t: t.decision)
    if acting:
        record["stages"] = [t.stage for t in attempts if t.stage]
    save(path, record)
    print(f"{scenario['id']} {path.stem}: {decision.verdict} | {record['approved_action']} | {len(attempts)} attempts | "
          f"{agent.tokens[2]} tokens | {decision.reason[:200]}", flush=True)


def check_scenarios(names, runs, arms=()):
    """arms: (run function, results file) pairs that investigate the same live incident."""
    work = [(load_scenario(name), [run for run, path in arms if name not in finished(path)]) for name in names]
    if arms:
        work = [(scenario, agents) for scenario, agents in work if agents]
    SCENARIO_RESULTS.parent.mkdir(exist_ok=True)
    subprocess.run(["make", "env-up"], check=True)
    records = [check_scenario(scenario, number, agents) for number in range(1, runs + 1) for scenario, agents in work]
    print(f"{'Scenario':28} {'Runs':>4} {'Cause seen':>16} {'Evidence':>8} {'Flaky':>5}")
    for name in names:
        rows = [r for r in records if r["scenario"] == name]
        if not rows:
            continue
        full = sum("evidence" in r and all(c["passed"] for c in r["evidence"]) for r in rows)
        causes = {"+".join(r.get("observed_components") or ["none"]) for r in rows}
        print(f"{name:28} {len(rows):4} {'/'.join(sorted(causes)):>16} {f'{full}/{len(rows)}':>8} "
              f"{sum(r['flaky'] for r in rows):5}")


def load_key():
    key = Path(".lab/openrouter.key")
    api_key = os.environ.pop("OPENROUTER_API_KEY", "") or (key.read_text().strip() if key.is_file() else "")
    if not api_key:
        raise SystemExit("Set OPENROUTER_API_KEY or create .lab/openrouter.key before running.")
    return api_key


def enable_model(api_key):
    # This model ID is newer than the bundled LiteLLM metadata.
    os.environ.update(OPENROUTER_API_KEY=api_key, OVERRIDE_MAX_CONTENT_SIZE="1048576", OVERRIDE_MAX_OUTPUT_TOKEN="16384",
                      LITELLM_LOCAL_MODEL_COST_MAP="True")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--agent", choices=["holmes", "none"])
    parser.add_argument("--scenarios", choices=["builtin", "examples", "all", *SCENARIOS])
    parser.add_argument("--runs", type=int, default=1)
    parser.add_argument("--gate", choices=["on", "off"], default="off",
                        help="on: review proposals with gate.py, by default for holmes on all scenarios")
    parser.add_argument("--without", choices=["rival_hypotheses", "timeline"],
                        help="ablation: also run gate v2 with this check turned off")
    args = parser.parse_args()
    if args.without and args.gate != "on":
        parser.error("--without needs --gate on")
    if args.gate == "on":
        args.agent, args.scenarios = args.agent or "holmes", args.scenarios or "all"
        if args.agent == "none" or args.scenarios == "builtin":
            parser.error("--gate on needs --agent holmes and scenario files")
    if not args.agent or not args.scenarios:
        parser.error("--agent and --scenarios are required unless --gate is on")
    if args.agent == "none" and args.scenarios == "builtin":
        parser.error("builtin needs --agent holmes")
    if args.runs < 1 or (args.agent == "holmes" and args.runs != 1):
        parser.error("--runs must be at least 1 and applies to --agent none only")
    if args.agent == "holmes":
        api_key = load_key()
    if args.scenarios != "builtin":
        names = {"examples": list(EXAMPLES), "all": list(SCENARIOS)}.get(args.scenarios, [args.scenarios])
        if args.scenarios == "all":
            random.Random(0).shuffle(names)  # fixed order that mixes the groups
        arms = []
        if args.agent == "holmes":
            enable_model(api_key)
            arms = [(run_ungated, FULL_RESULTS)]
            if args.gate == "on":
                # Every agent sees the same live incident. Finished answers are kept.
                gates = [(proposal_gate.V1, GATE_RESULTS)]
                if args.without:
                    gates.append((tuple(c for c in proposal_gate.V2 if c != args.without),
                                  Path(f"results/gate_v2_without_{args.without}.jsonl")))
                arms += [(functools.partial(run_gated, checks, path), path) for checks, path in gates]
                # Last, because it changes the lab. It also writes the gate v2 row.
                arms.append((functools.partial(run_gated, proposal_gate.V2, GATE_V3_RESULTS, acting=True), GATE_V3_RESULTS))
        check_scenarios(names, args.runs, arms)
        return
    RESULTS.parent.mkdir(exist_ok=True)
    subprocess.run(["make", "env-up"], check=True)
    enable_model(api_key)
    from lab.holmes_agent import MODEL, investigate, telemetry
    for name in BUILTIN:
        run(name, investigate, telemetry, MODEL)


if __name__ == "__main__":
    main()
