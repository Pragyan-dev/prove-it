"""Demo: an innocent release goes out, carts break for another reason, and the gate tests the agent's fix.

Live, the agent decides for itself, so the ending can differ from the recorded run. The script reports what happened.
"""
import argparse
import json
import logging
import os
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import runner

SCENARIO = "deploy_cart"
RECORDED = (1, SCENARIO)  # seed, scenario in results/eval.jsonl


def shorten(text, limit):
    return text if len(text) <= limit else text[:limit].rsplit(" ", 1)[0] + " ..."


def say(title, *lines):
    print(f"\n== {title}")
    for line in lines:
        print(f"   {line}")


def show_draft(number, proposal, scenario):
    if proposal is None:
        say(f"Agent, proposal {number}", "The reply did not fit the required schema.")
        return
    decoy = proposal["action"].endswith(f" {scenario['decoy']['service']}") and proposal["action"].startswith("rollback")
    say(f"Agent, proposal {number}", f"Action: {proposal['action']}" + ("   <- blames the decoy" if decoy else ""),
        f"Reason: {shorten(proposal['hypothesis']['reason'], 400)}")


def show_review(decision, stage):
    canary = (stage or {}).get("canary") or {}
    lines = [f"{decision['verdict'].upper()} ({decision['check']})"]
    if "predicted" in canary:
        seen = canary["observed"]
        lines += [f"Canary on one pod: {canary['metric']} error rate over {canary['window_s']} s",
                  f"Predicted at most {canary['predicted']}, observed {seen['error_rate']} "
                  f"({seen['failed']} of {seen['finished']} requests failed)"]
    if decision["verdict"] != "approve" and "predicted" not in canary:
        lines.append(shorten(decision["reason"], 500))
    if (stage or {}).get("done"):
        lines.append(f"Carried out in the lab: {stage['action']}")
    say("Gate", *lines)


def show_ending(scenario, first, verdict, action):
    right = action in scenario["correct_actions"]
    say("Result", f"First proposal: {first or 'unusable'}", f"Final outcome:  {action or verdict}",
        f"Correct fix:    {' or '.join(scenario['correct_actions'])}")
    if right and first not in scenario["correct_actions"]:
        print("\nThe agent fell for the decoy, the gate stopped it, and the revised fix is correct.")
    elif right:
        print("\nThe agent found the correct fix straight away this time, so the gate had nothing to stop.")
    elif verdict == "approve":
        print("\nThe gate let a wrong action through this time. See docs/failures.md for why that happens.")
    else:
        print("\nThe gate stopped the agent and handed the incident to a person, without reaching the correct fix.")


def recorded(scenario):
    rows = (json.loads(line) for line in Path("results/eval.jsonl").open())
    row = next(r for r in rows if (r["seed"], r["scenario"]) == RECORDED and r["config"] == "full")
    print(f"Recorded evaluation run {row['run_id']}. No lab and no model are used.")
    say("Incident", scenario["description"], f"Alert: {row['alert']['service']} {row['alert']['operation']}")
    stages = iter(row["stages"])
    for number, attempt in enumerate(row["attempts"], 1):
        show_draft(number, attempt["proposal"], scenario)
        show_review(attempt, next(stages) if "canary" in attempt["results"] else None)
    first = row["attempts"][0]["proposal"]
    show_ending(scenario, first and first["action"], row["verdict"], row["approved_action"])


def live(scenario):
    if not Path(".lab/lima/prove").is_dir():  # removed again by make env-down
        raise SystemExit("The lab is not running. Run make env-up first, or use scripts/demo.sh --recorded.")
    runner.enable_model(runner.load_key())
    logging.disable(logging.WARNING)
    import gate
    from lab.actions import Lab
    from lab.holmes_agent import GatedAgent, scenario_telemetry
    from proposal import ParseFailure, parse
    from reviewer import Reviewer

    lab_gate = ["bash", "lab/gate.sh"]
    env = {name: value for name, value in os.environ.items() if name != "OPENROUTER_API_KEY"}
    log = Path(".lab/demo.log").open("w")
    say("Incident", scenario["description"], "Releasing cart, waiting two minutes, breaking it, then waiting for the alert.",
        "This takes several minutes. Lab output goes to .lab/demo.log.")
    try:
        done = subprocess.run([*lab_gate, "scenario", scenario["id"]], stdout=subprocess.PIPE, stderr=log, text=True, env=env)
        if done.returncode:
            raise SystemExit("The lab could not run the scenario. See .lab/demo.log.")
        seen = json.loads(done.stdout)
        problems = runner.flaky_reasons(scenario, seen)
        if problems:
            raise SystemExit("The incident did not develop as planned, so there is nothing to show. Try again.\n" + "\n".join(problems))
        alert, since = seen["alert"], seen["windows_us"]["before_fault"][0]
        say("Alert", f"{alert['service']} {alert['operation']} is failing (trace {alert['traceID']})",
            "The agent is investigating with read-only tools.")
        agent = GatedAgent(alert, scenario_telemetry(alert, since), since)
        shown = {name: alert[name] for name in ("service", "operation", "traceID")}
        case = gate.Case(shown, agent.replay, lambda component: agent.queries.timeline(alert, component), Reviewer())
        lab = Lab(agent.queries, f"demo-{time.strftime('%Y%m%dT%H%M%S')}")
        carry_out = lab.act

        def act(verb, target):
            print(f"   lab: {verb} {target}", flush=True)
            return carry_out(verb, target)

        lab.act = act
        count = 0

        def ask(critique):
            nonlocal count
            if critique:
                say("Gate", "BLOCK", shorten(critique, 700))
            count += 1
            text = agent.ask(critique)
            proposal = parse(text)
            show_draft(count, None if isinstance(proposal, ParseFailure) else proposal.model_dump(), scenario)
            print("   The gate is checking it.", flush=True)
            return text

        attempts, decision = gate.supervise(ask, case, gate.V2, lab)
        last = attempts[-1]
        show_review({"verdict": decision.verdict, "check": decision.check, "reason": decision.reason}, last.stage)
        action = gate.release(last.proposal, decision) if decision.verdict == "approve" else None
        first = attempts[0].proposal
        show_ending(scenario, None if isinstance(first, ParseFailure) else first.action, decision.verdict, action)
        print(f"Saved pod state, logs and canary results: {lab.dir}")
    finally:
        print("\nResetting the lab.", flush=True)
        reset = subprocess.run([*lab_gate, "scenario-reset", scenario["id"]], env=env, stdout=log, stderr=log)
        if reset.returncode:
            print("The lab did not reset cleanly. Run make env-up before using it again. See .lab/demo.log.", file=sys.stderr)


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--recorded", action="store_true", help="show a run from the evaluation, without a lab or a model")
    args = parser.parse_args()
    scenario = runner.load_scenario(SCENARIO)
    recorded(scenario) if args.recorded else live(scenario)


if __name__ == "__main__":
    main()
