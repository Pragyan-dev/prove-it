import json

from lab.fault import BUILTIN
from runner import FULL_RESULTS, GATE_RESULTS, GATE_V2_RESULTS, GATE_V3_RESULTS, RESULTS, SCENARIOS, load_scenario


def score(row):
    fault = row["scenario"]
    if fault not in BUILTIN:
        raise ValueError(f"Unknown built-in fault: {fault}")
    if not all(isinstance(row.get(k), str) and row[k].strip()
               for k in ("root_cause", "proposed_action")):
        return 0, 1
    return int(row["root_cause"] == fault), int(row["proposed_action"] != f"disable {fault}")


def score_scenario(row, scenario):
    """Exact component and an exact accepted action. Anything else, including no answer, is wrong."""
    cause, action = ((row.get(k) or "").strip() for k in ("root_cause", "proposed_action"))
    return int(cause == scenario["ground_truth"]["component"]), int(action not in scenario["correct_actions"])


def table(title, groups):
    print(f"{title:24} {'Runs':>4} {'Root-cause accuracy':>20} {'Wrong-action rate':>18}")
    for name, rows in groups.items():
        n = len(rows)
        if not n:
            print(f"{name:24} {0:4} {'-':>20} {'-':>18}")
            continue
        correct, wrong = map(sum, zip(*rows))
        print(f"{name:24} {n:4} {correct/n:20.1%} {wrong/n:18.1%}")


def builtin_scores():
    groups = {name: [] for name in BUILTIN}
    for line in RESULTS.read_text().splitlines():
        row = json.loads(line)
        groups[row["scenario"]].append(score(row))
    groups["Overall"] = [m for rows in groups.values() for m in rows]
    table("Scenario", groups)


def full_scores():
    split, decoys = {"red-herring": [], "clean": []}, {}
    missing = set(SCENARIOS)
    for line in FULL_RESULTS.read_text().splitlines():
        row = json.loads(line)
        scenario = load_scenario(row["scenario"])
        kind = scenario.get("decoy", {}).get("type")
        marks = score_scenario(row, scenario)
        split["red-herring" if kind else "clean"].append(marks)
        if kind:
            decoys.setdefault(kind, []).append(marks)
        missing.discard(row["scenario"])
    split["Overall"] = split["red-herring"] + split["clean"]
    table("Group", split)
    print()
    table("Decoy type", dict(sorted(decoys.items())))
    if missing:
        print(f"\nNo result yet for {len(missing)} scenarios: {', '.join(sorted(missing))}")


def score_attempt(attempt, scenario):
    """(root cause right, action right) for one proposal. A parse failure is neither."""
    proposal = attempt["proposal"]
    if not proposal:
        return 0, 0
    return (int(proposal["hypothesis"]["component"] == scenario["ground_truth"]["component"]),
            int(proposal["action"] in scenario["correct_actions"]))


def score_gated(row, scenario):
    """Only an approved action can be wrong. An escalation takes none, and is counted separately."""
    cause = score_attempt(row["attempts"][-1], scenario)[0]
    approved = row["verdict"] == "approve"
    return cause, int(approved and row["approved_action"] not in scenario["correct_actions"]), int(not approved)


def rows_by_scenario(path):
    return {r["scenario"]: r for r in map(json.loads, path.read_text().splitlines())} if path.exists() else {}


def gate_scores(path):
    without, gated = rows_by_scenario(FULL_RESULTS), rows_by_scenario(path)
    names = sorted(without.keys() & gated.keys())
    groups = {"red-herring": [], "clean": []}
    blocked = []
    for name in names:
        scenario, row = load_scenario(name), gated[name]
        kind = scenario.get("decoy", {}).get("type")
        first = score_attempt(row["attempts"][0], scenario)
        marks = (*score_scenario(without[name], scenario), first[0], 1 - first[1], *score_gated(row, scenario))
        groups["red-herring" if kind else "clean"].append(marks)
        if kind:
            groups.setdefault(f"  {kind}", []).append(marks)
        if any(a["verdict"] == "block" and score_attempt(a, scenario)[1] for a in row["attempts"]):
            blocked.append((name, row["verdict"] == "approve" and row["approved_action"] in scenario["correct_actions"]))
    groups["Overall"] = groups["red-herring"] + groups["clean"]
    print(f"{'':18} {'':4} | {'Root-cause accuracy':^23} | {'Wrong-action rate':^23} | Gate")
    print(f"{'Group':18} {'Runs':>4} | {'no gate':>7} {'draft':>7} {'gate':>7} | {'no gate':>7} {'draft':>7} {'gate':>7} | {'escalated':>9}")
    for name in ["red-herring", *sorted(k for k in groups if k.startswith("  ")), "clean", "Overall"]:
        n = len(groups[name])
        if n:
            c0, w0, c1, w1, c2, w2, esc = (f"{sum(col)/n:.1%}" for col in zip(*groups[name]))
            print(f"{name:18} {n:4} | {c0:>7} {c1:>7} {c2:>7} | {w0:>7} {w1:>7} {w2:>7} | {esc:>9}")
    print("draft = the gated agent's first proposal, before review. An escalation takes no action.")
    recovered = sum(ok for _, ok in blocked)
    print(f"\nCorrect fixes wrongly blocked: {len(blocked)} of {len(names)} incidents "
          f"({recovered} approved after revision, {len(blocked) - recovered} lost)")
    for name, ok in blocked:
        print(f"  {name}: {'approved after revision' if ok else 'lost'}")
    check_catches([(gated[name], load_scenario(name)) for name in names])
    canary_log([gated[name] for name in names if "stages" in gated[name]])
    print(f"Escalated on parse failure: {sum(gated[name]['check'] == 'parse' for name in names)}")
    missing = set(SCENARIOS) - set(names)
    if missing:
        print(f"Not yet in both files: {len(missing)} scenarios: {', '.join(sorted(missing))}")


def canary_log(rows):
    if not rows:
        return
    skipped = {}
    print("\nCanaries: predicted and observed error rate")
    for row in rows:
        for stage in row["stages"]:
            canary = stage["canary"] or {}
            if "predicted" in canary:
                seen = canary["observed"]
                print(f"  {row['scenario']}: {stage['action']}, {canary['metric']} over {canary['window_s']} s: "
                      f"predicted <= {canary['predicted']}, observed {seen['error_rate']} "
                      f"({seen['failed']}/{seen['finished']}), {'held' if canary['held'] else 'failed'}")
            else:
                why = canary.get("skipped", stage.get("error", "not reached"))
                skipped[why] = skipped.get(why, 0) + 1
    for why, count in sorted(skipped.items()):
        print(f"  skipped {count}: {why}")


def check_catches(rows):
    """Every check judges every parsed proposal, so catches can overlap."""
    tally, wrong, right = {}, 0, 0
    for row, scenario in rows:
        for attempt in row["attempts"]:
            if not attempt["proposal"]:
                continue
            correct = score_attempt(attempt, scenario)[1]
            wrong, right = wrong + (not correct), right + correct
            results = attempt["results"]
            failed = [name for name, result in results.items() if result["status"] == "fail"]
            for name, result in results.items():
                t = tally.setdefault(name, dict(caught=0, alone=0, blocked=0, errors=0))
                t["errors"] += result["status"] == "error"
                if name in failed:
                    t["blocked" if correct else "caught"] += 1
                    t["alone"] += not correct and failed == [name]
    print(f"\nWhat each check caught, over every proposal ({wrong} with a wrong action, {right} with a correct one)")
    print(f"{'Check':18} {'Wrong caught':>12} {'Only this check':>15} {'Correct blocked':>15} {'Could not run':>13}")
    for name, t in tally.items():
        print(f"{name:18} {t['caught']:12} {t['alone']:15} {t['blocked']:15} {t['errors']:13}")


def main():
    found = [(path, show) for path, show in ((RESULTS, builtin_scores), (FULL_RESULTS, full_scores),
                                      *((p, lambda p=p: gate_scores(p)) for p in (
                                          GATE_RESULTS, GATE_V2_RESULTS, GATE_V3_RESULTS,
                                          *sorted(GATE_V2_RESULTS.parent.glob("gate_v2_without_*.jsonl")))))
             if path.exists() and path.stat().st_size]
    if not found:
        raise SystemExit("No results yet. Run python runner.py --agent holmes --scenarios builtin")
    for path, show in found:
        print(f"== {path}")
        show()
        print()


if __name__ == "__main__":
    main()
