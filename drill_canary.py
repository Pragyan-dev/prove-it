"""Operator drill for the action stage. Fixed proposals stand in for the agent, so no model is called.

Results go to results/drill_canary.jsonl and are never scored.
"""
import json
import os
import subprocess
import time
from pathlib import Path

import gate
from lab.actions import Lab
from lab.holmes_agent import read, releases
from lab.queries import Queries
from runner import flaky_reasons, load_scenario

CHARGE = {"service": "payment", "operation": "oteldemo.PaymentService/Charge"}


def proposal(queries, action, threshold, window):
    start, end = queries.window()
    query = {**CHARGE, "status": "error", "start": start, "end": end}
    return json.dumps({
        "hypothesis": {"component": "payment", "reason": "operator drill"},
        "evidence": [{"tool": "count_spans", "query": query, "claimed_result": queries.run("count_spans", query)}],
        "action": action,
        "expected_effect": {"metric": CHARGE, "threshold": threshold, "time_window_s": window}})


def pods(service):
    items = json.loads(read("get", "pods", "-l", f"opentelemetry.io/name={service}", "-o", "json"))["items"]
    return sorted(("canary " if "prove/canary" in p["metadata"]["labels"] else "") + p["status"]["phase"] for p in items)


def main():
    scenario = load_scenario("innocent_deploy")
    env = {k: v for k, v in os.environ.items() if k != "OPENROUTER_API_KEY"}
    lab_gate = ["bash", "lab/gate.sh"]
    try:
        seen = json.loads(subprocess.check_output([*lab_gate, "scenario", scenario["id"]], text=True, env=env))
        print("scenario flaky:", flaky_reasons(scenario, seen))
        queries = Queries(read, releases, seen["windows_us"]["before_fault"][0], time.time_ns() // 1000)
        case = gate.Case(seen["alert"], queries.run, lambda component: queries.timeline(seen["alert"], component))
        for label, fixed in [
            # The release is innocent, so rolling it back cannot fix charges: the first prediction must fail.
            # The second predicts nothing (any error rate passes), which exercises the full rollback.
            ("rollback", [("rollback payment", 0.05, 60), ("rollback payment", 1.0, 60)]),
            ("scale", [("scale payment", 0.05, 60)]),
            ("restart", [("restart cart", 0.05, 60)]),
            ("disable", [("disable paymentFailure", 0.05, 60)]),
        ]:
            lab = Lab(queries, f"drill-{label}-{time.strftime('%Y%m%dT%H%M%S')}")
            replies = iter(fixed)
            attempts, decision = gate.supervise(lambda critique: proposal(queries, *next(replies)), case, gate.V1, lab)
            row = {"drill": label, "verdict": decision.verdict, "stages": [a.stage for a in attempts],
                   "critiques": [a.decision.critique for a in attempts], "pods_after": pods("payment")}
            with Path("results/drill_canary.jsonl").open("a") as out:
                print(json.dumps(row), file=out)
            for stage in row["stages"]:
                print(label, json.dumps({k: v for k, v in stage.items() if k != "snapshot"}),
                      "snapshot:", (stage["snapshot"] or {}).get("files"), flush=True)
            print(label, "->", decision.verdict, "| payment pods:", row["pods_after"], flush=True)
        time.sleep(60)
        now = time.time_ns() // 1000
        print("payment error rate after disabling the flag:", queries.error_rate(*CHARGE.values(), now - 45 * 10**6, now - 10**6))
    finally:
        subprocess.run([*lab_gate, "scenario-reset", scenario["id"]], check=True, env=env)
        print("after reset | payment pods:", pods("payment"))


if __name__ == "__main__":
    main()
