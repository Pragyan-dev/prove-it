"""Compare gate configurations on every scenario, with repeated live incidents ("seeds").

Every configuration sees the same live incident and starts from the same first draft. Two configurations
take different paths only once their checks return different critiques, and shared steps run once.
Each row still carries the full time and tokens of its own path.
"""
import argparse
import functools
import json
import os
import random
import statistics
import subprocess
import time
import urllib.request
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

import gate
import runner
from proposal import ParseFailure, parse
from reviewer import within
from runner import SCENARIOS, load_scenario
from score import score_attempt, score_scenario

ROWS = Path("results/eval.jsonl")
INCIDENTS = Path("results/eval_incidents.jsonl")
ERRORS = Path("results/eval_errors.jsonl")
SUMMARY = Path("results/summary.md")
CHART = Path("results/summary.svg")
CARRYOVER = Path("results/carryover.json")
SEEDS = (1, 2, 3)
PASSES = 3  # a flaky incident is recorded, then tried again in the next pass
CONFIGS = {
    "no_gate": ("1. No gate", ()),
    "policy": ("2. Policy only", ("policy",)),
    "evidence": ("3. Policy + evidence replay", ("policy", "evidence")),
    "rivals": ("4. + Rival hypotheses", ("policy", "evidence", "rival_hypotheses")),
    "timeline": ("5. + Timeline", gate.V2),
    "full": ("6. Full gate (+ canary)", gate.V2),
}
AGENT_LIMIT_S = 300  # a hung model call abandons the incident, which is tried again later
BUDGET_USD = 2.90  # total spend on the OpenRouter key, which also has its own $3 limit
T_95 = {2: 12.706, 3: 4.303, 4: 3.182, 5: 2.776}  # two-sided 95%, by number of seeds


# ---------------------------------------------------------------- running

@dataclass
class Node:
    text: str
    messages: list
    seconds: float
    tokens: int


class Conversations:
    """The agent's replies, keyed by the critiques that led to them."""

    def __init__(self, agent):
        self.agent, self.nodes = agent, {}

    def path(self):
        """A fresh ask() for one configuration, and the list of replies it went through."""
        history, visited = [], []

        def ask(critique):
            if critique is not None:
                history.append(critique)
            key = tuple(history)
            if key not in self.nodes:
                if key:
                    self.agent.messages = self.nodes[key[:-1]].messages
                start, used = time.monotonic(), self.agent.tokens[2]
                text = within(AGENT_LIMIT_S, lambda: self.agent.ask(critique))
                self.nodes[key] = Node(text, self.agent.messages, time.monotonic() - start, self.agent.tokens[2] - used)
            visited.append(self.nodes[key])
            return self.nodes[key].text

        return ask, visited


def make_row(config, visited, attempts, decision):
    last = attempts[-1].proposal
    seconds = sum(n.seconds for n in visited[1:])
    seconds += sum(r["seconds"] for a in attempts for r in a.reviewed.results.values())
    seconds += sum(a.stage["seconds"] for a in attempts if a.stage)
    reviewer = sum(r["tokens"] for a in attempts for r in a.reviewed.results.values())
    agent = sum(n.tokens for n in visited)
    return {
        "config": config, "verdict": decision.verdict, "check": decision.check, "reason": decision.reason,
        "approved_action": gate.release(last, decision) if decision.verdict == "approve" else None,
        "attempts": [{"answer": a.text, "proposal": None if isinstance(a.proposal, ParseFailure) else a.proposal.model_dump(),
                      "verdict": a.decision.verdict, "check": a.decision.check, "reason": a.decision.reason,
                      "critique": a.decision.critique, "results": a.decision.results} for a in attempts],
        "stages": [a.stage for a in attempts if a.stage], "added_seconds": round(seconds, 3),
        "agent_seconds": round(sum(n.seconds for n in visited), 3),
        "agent_tokens": agent, "reviewer_tokens": reviewer, "total_tokens": agent + reviewer,
    }


def no_gate(ask, visited):
    """Take the first draft as it is. Unusable output is an action nobody can carry out, so it scores as wrong."""
    proposal = parse(ask(None))
    if isinstance(proposal, ParseFailure):
        decision = gate.Decision("unusable", "parse", proposal.reason)
    else:
        decision = gate.Decision("approve", "none", "No gate.")
    return make_row("no_gate", visited, [gate.Attempt(visited[0].text, proposal, decision, decision)], decision)


def compare(agent, case, lab):
    """One row per configuration. The one that changes the lab goes last."""
    conversations = Conversations(agent)
    rows = [no_gate(*conversations.path())]
    for config, (_, checks) in CONFIGS.items():
        if config != "no_gate":
            ask, visited = conversations.path()
            attempts, decision = gate.supervise(ask, case, checks, lab if config == "full" else None)
            rows.append(make_row(config, visited, attempts, decision))
    return rows


def trace_store_started_us():
    from lab.holmes_agent import read

    pods = json.loads(read("get", "pods", "-l", "app.kubernetes.io/name=jaeger", "-o", "json"))["items"]
    started = pods[0]["status"]["containerStatuses"][0]["state"]["running"]["startedAt"]
    return int(datetime.fromisoformat(started.replace("Z", "+00:00")).timestamp() * 1e6)


def investigate(seed, scenario, seen):
    from lab.actions import Lab
    from lab.holmes_agent import MODEL, GatedAgent, scenario_telemetry
    from reviewer import Reviewer

    alert, since = seen["alert"], seen["windows_us"]["before_fault"][0]
    run_id = f"eval-s{seed}-{scenario['id']}-{time.strftime('%Y%m%dT%H%M%S')}"
    try:
        snapshot = scenario_telemetry(alert, since)
        baseline = within(AGENT_LIMIT_S, lambda: runner.ungated(scenario, alert, snapshot))
        agent, reviewer = GatedAgent(alert, snapshot, since, seed), Reviewer()
        shown = {"service": alert["service"], "operation": alert["operation"], "traceID": alert["traceID"]}
        case = gate.Case(shown, agent.replay, lambda component: agent.queries.timeline(alert, component), reviewer, {})
        lab = Lab(agent.queries, run_id)
        rows = compare(agent, case, lab)
        if trace_store_started_us() > since:
            raise RuntimeError("Jaeger restarted during the incident, so telemetry was lost")
        lab.save("incident.json", {"alert": alert, "snapshot": snapshot, "windows_us": seen["windows_us"]})
    except Exception as error:
        runner.save(ERRORS, {"seed": seed, "scenario": scenario["id"], "error": f"{type(error).__name__}: {str(error)[:500]}"})
        raise
    common = {"seed": seed, "scenario": scenario["id"], "decoy_type": scenario.get("decoy", {}).get("type"),
              "run_id": run_id, "model": MODEL, "reviewer_model": reviewer.model, "reviewer_calls": reviewer.calls, "resent": agent.resent, "alert": alert}
    baseline = {k: v for k, v in baseline.items() if k not in ("snapshot", "alert")}
    lines = [json.dumps({**common, "config": "baseline", **baseline})]
    lines += [json.dumps({**common, **row}) for row in rows]
    with ROWS.open("a") as out:  # all rows of an incident or none
        out.write("\n".join(lines) + "\n")
    print(f"seed {seed} {scenario['id']}: " + " | ".join(
        f"{r['config']}={r['approved_action'] or r['verdict']}" for r in rows), flush=True)


def spent():
    """Dollars used on the key so far, as OpenRouter reports it."""
    request = urllib.request.Request("https://openrouter.ai/api/v1/key",
                                     headers={"Authorization": f"Bearer {os.environ['OPENROUTER_API_KEY']}"})
    with urllib.request.urlopen(request, timeout=30) as reply:
        return json.load(reply)["data"]["usage"]


def finished():
    return {(r["seed"], r["scenario"]) for r in read_rows()}


def run(names, seeds):
    api_key = runner.load_key()
    runner.enable_model(api_key)
    runner.SCENARIO_RESULTS = INCIDENTS
    INCIDENTS.parent.mkdir(exist_ok=True)
    failures = 0
    for number in range(PASSES):
        done = finished()
        todo = [(s, n) for s in seeds for n in random.Random(s).sample(names, len(names)) if (s, n) not in done]
        if not todo:
            break
        print(f"pass {number + 1}: {len(todo)} incidents to run", flush=True)
        subprocess.run(["make", "env-up"], check=True)
        for seed, name in todo:
            used = spent()
            print(f"spent ${used:.3f} of ${BUDGET_USD:.2f}", flush=True)
            if used >= BUDGET_USD:
                raise SystemExit("Stopped at the budget. Finished rows are kept.")
            runner.check_scenario(load_scenario(name), seed, [functools.partial(investigate, seed)])
            failures = 0 if (seed, name) in finished() else failures + 1
            if failures == 5:
                raise SystemExit("Stopped after five incidents in a row without a result. Rerun to resume.")


# ---------------------------------------------------------------- reporting

def read_rows():
    return [json.loads(line) for line in ROWS.read_text().splitlines()] if ROWS.exists() else []


def measure(row, scenario):
    """wrong action, correct fix blocked, correct fix lost, right cause, added seconds, tokens"""
    if row["config"] == "baseline":
        cause, wrong = score_scenario(row, scenario)
        return dict(wrong=wrong, blocked=0, lost=0, cause=cause, added=0.0, tokens=row["total_tokens"])
    right = row["approved_action"] in scenario["correct_actions"]
    stopped = any(a["verdict"] != "approve" and score_attempt(a, scenario)[1] for a in row["attempts"])
    wrong = row["verdict"] == "unusable" or (row["verdict"] == "approve" and not right)
    return dict(wrong=int(wrong), blocked=int(stopped), lost=int(stopped and not right),
                cause=score_attempt(row["attempts"][-1], scenario)[0], added=row["added_seconds"], tokens=row["total_tokens"])


def interval(per_seed, low=0.0, high=None):
    """Mean over seeds and a 95% t interval, clipped to possible values."""
    mean = statistics.mean(per_seed)
    if len(per_seed) not in T_95:
        return mean, None, None
    half = T_95[len(per_seed)] * statistics.stdev(per_seed) / len(per_seed) ** 0.5
    return mean, max(low, mean - half), mean + half if high is None else min(high, mean + half)


def summarize(rows, scenarios):
    """group -> config -> metric -> (mean, low, high)"""
    groups = {"All": {}, "Red-herring": {}, "Clean": {}}
    for row in rows:
        kind = scenarios[row["scenario"]].get("decoy", {}).get("type")
        for group in ("All", "Red-herring" if kind else "Clean", *([f"Decoy: {kind}"] if kind else [])):
            groups.setdefault(group, {}).setdefault(row["config"], {}).setdefault(row["seed"], []).append(
                measure(row, scenarios[row["scenario"]]))
    out = {}
    for group, configs in groups.items():
        for config, seeds in configs.items():
            cell = out.setdefault(group, {}).setdefault(config, {"n": sum(map(len, seeds.values()))})
            for metric in ("wrong", "blocked", "lost", "cause"):
                cell[metric] = interval([100 * statistics.mean(m[metric] for m in ms) for ms in seeds.values()], high=100.0)
            cell["added"] = interval([statistics.median(m["added"] for m in ms) for ms in seeds.values()])
            cell["tokens"] = interval([statistics.mean(m["tokens"] for m in ms) for ms in seeds.values()])
    return out


def show(value, form):
    mean, low, high = value
    text = format(mean, form)
    return text if low is None else f"{text} [{format(low, form)}, {format(high, form)}]"


def table(cells):
    lines = ["| Config | Runs | Wrong-action rate % | Correct fixes blocked % | of which lost % | Root-cause accuracy % "
             "| Median added latency s | Tokens per incident |", "| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |"]
    for config, (label, _) in CONFIGS.items():
        if config in cells:
            c = cells[config]
            lines.append(f"| {label} | {c['n']} | {show(c['wrong'], '.1f')} | {show(c['blocked'], '.1f')} | "
                         f"{show(c['lost'], '.1f')} | {show(c['cause'], '.1f')} | {show(c['added'], '.1f')} | "
                         f"{show(c['tokens'], ',.0f')} |")
    return "\n".join(lines)


def chart(summary):
    """Wrong-action rate by configuration, red-herring against clean. Static SVG, so it needs no new package."""
    left, right, top, step = 230, 640, 92, 46
    x = lambda v: left + (right - left) * v / 100
    height = top + step * len(CONFIGS) + 48
    series = (("Red-herring", "#257de0", -8), ("Clean", "#f47230", 8))
    out = [f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 700 {height}" font-family="system-ui, sans-serif" '
           'font-size="13" role="img" aria-label="Wrong-action rate by gate configuration">',
           f'<rect width="700" height="{height}" fill="#ffffff"/>',
           '<text x="16" y="28" font-size="16" font-weight="600" fill="#191919">Wrong-action rate by gate configuration</text>',
           '<text x="16" y="48" fill="#666666">Mean over seeds with 95% confidence interval. Lower is better.</text>']
    for n, (name, color, _) in enumerate(series):
        out.append(f'<circle cx="{22 + n * 110}" cy="68" r="5" fill="{color}"/>'
                   f'<text x="{33 + n * 110}" y="72" fill="#191919">{name}</text>')
    bottom = top + step * len(CONFIGS)
    for tick in range(0, 101, 25):
        out.append(f'<line x1="{x(tick)}" x2="{x(tick)}" y1="{top}" y2="{bottom}" stroke="#e6e6e6"/>'
                   f'<text x="{x(tick)}" y="{bottom + 20}" text-anchor="middle" fill="#666666">{tick}%</text>')
    for n, (config, (label, _)) in enumerate(CONFIGS.items()):
        y = top + step * (n + 0.5)
        out.append(f'<text x="{left - 14}" y="{y + 4}" text-anchor="end" fill="#191919">{label}</text>')
        for name, color, shift in series:
            cell = summary.get(name, {}).get(config)
            if not cell:
                continue
            mean, low, high = cell["wrong"]
            if low is not None:
                out.append(f'<line x1="{x(low):.1f}" x2="{x(high):.1f}" y1="{y + shift}" y2="{y + shift}" '
                           f'stroke="{color}" stroke-width="2"/>')
            out.append(f'<circle cx="{x(mean):.1f}" cy="{y + shift}" r="5" fill="{color}" stroke="#ffffff" stroke-width="2"/>')
            out.append(f'<text x="{x(high if high is not None else mean) + 9:.1f}" y="{y + shift + 4}" font-size="11" '
                       f'fill="#666666">{mean:.0f}%</text>')
    CHART.write_text("\n".join([*out, "</svg>"]) + "\n")


def canary_lines(rows):
    lines, skipped = [], {}
    for row in rows:
        for stage in row.get("stages", []):
            canary = stage["canary"] or {}
            if "predicted" in canary:
                seen = canary["observed"]
                lines.append(f"| {row['seed']} | {row['scenario']} | {stage['action']} | {canary['metric']} | "
                             f"{canary['predicted']} | {seen['error_rate']} ({seen['failed']}/{seen['finished']}) | "
                             f"{'held' if canary['held'] else 'failed'} |")
            else:
                why = canary.get("skipped") or stage.get("error", "not reached")
                skipped[why] = skipped.get(why, 0) + 1
    out = [f"{len(lines)} canaries ran."]
    if lines:
        out += ["", "| Seed | Scenario | Action | Metric | Predicted at most | Observed | Result |",
                "| ---: | --- | --- | --- | ---: | ---: | --- |", *lines]
    return "\n".join(out + [""] + [f"- Skipped {n}: {why}" for why, n in sorted(skipped.items(), key=lambda p: -p[1])])


def paired_lines(marks, keys):
    """Every config sees the same incidents, so compare them one by one."""
    out = ["| Compared with the config before it | Wrong actions prevented | New wrong actions |", "| --- | ---: | ---: |"]
    order = list(CONFIGS)
    for before, after in [*zip(order, order[1:]), ("no_gate", "full")]:
        better = sum(marks[k][before]["wrong"] > marks[k][after]["wrong"] for k in keys)
        worse = sum(marks[k][before]["wrong"] < marks[k][after]["wrong"] for k in keys)
        name = CONFIGS[after][0] if (before, after) != ("no_gate", "full") else "**Full gate against no gate**"
        out.append(f"| {name} | {better} | {worse} |")
    return "\n".join(out)


def reviewer_error_lines(marks, keys, rows):
    failed = {(r["seed"], r["scenario"]) for r in rows if r["config"] == "full" for a in r["attempts"]
              if a["results"].get("rival_hypotheses", {}).get("status") == "error"}
    kept = [k for k in keys if k not in failed]
    out = [f"In {len(failed)} incidents the reviewer's reply was incomplete, for example it skipped a rival. The gate escalates "
           "when a check cannot run, and this was not retried. The counts below show how much that matters.", "",
           "| Config | Fixes blocked, all | Fixes lost, all | Blocked, without those | Lost, without those |",
           "| --- | ---: | ---: | ---: | ---: |"]
    for config in ("rivals", "timeline", "full"):
        cells = [sum(marks[k][config][m] for k in group) for group in (keys, kept) for m in ("blocked", "lost")]
        out.append(f"| {CONFIGS[config][0]} | {cells[0]} of {len(keys)} | {cells[1]} | {cells[2]} of {len(kept)} | {cells[3]} |")
    return "\n".join(out)


def carryover_line(marks, keys):
    """Incidents whose telemetry still held failures from the incident before, listed in results/carryover.json."""
    if not CARRYOVER.exists():
        return ""
    held = {tuple(k) for k in json.loads(CARRYOVER.read_text())} & set(keys)
    rest = [k for k in keys if k not in held]
    rate = lambda config: f"{100 * sum(marks[k][config]['wrong'] for k in rest) / len(rest):.1f}%"
    return (f"\n- In {len(held)} of {len(keys)} incidents the telemetry also held failures left over from the incident before, mostly "
            "slow cart calls, so some clean scenarios were not fully clean. Without them the wrong-action rate is "
            f"{rate('no_gate')} with no gate and {rate('full')} with the full gate. The filter was fixed after this run.")


LIMITS = """- The 20 clean scenarios cover only six distinct setups, because five fault flags were approved. Treat them as repeats.
- No scenario has a rollback as the right fix, so the canary could only prevent mistakes here, never confirm a good rollback.
- An escalation never counts as wrong. Read the wrong-action rate together with the fixes lost.
- The prompt lists the flag names, and some of them hint at the cause. Real incidents are harder.
- Canaries saw little traffic, sometimes a single request.
- The timeline check accepts services that only pass an error along.
- The evidence check shows that a claim is true, not that it supports the diagnosis.
- Settings were fixed during earlier partial runs on some of these scenarios. Those rows are kept apart and not scored."""


def write_summary():
    rows = read_rows()
    if not rows:
        raise SystemExit("No results yet. Run python eval.py")
    scenarios = {name: load_scenario(name) for name in SCENARIOS}
    summary = summarize(rows, scenarios)
    chart(summary)
    export(rows)
    done = {(r["seed"], r["scenario"]) for r in rows}
    seeds = sorted({s for s, _ in done})
    incidents = [json.loads(line) for line in INCIDENTS.read_text().splitlines()] if INCIDENTS.exists() else []
    flaky = [i for i in incidents if i["flaky"]]
    errors = len(ERRORS.read_text().splitlines()) if ERRORS.exists() else 0
    missing = [f"{n} (seed {s})" for s in SEEDS for n in SCENARIOS if (s, n) not in done]
    parse_failures = sum(r["config"] == "no_gate" and r["verdict"] == "unusable" for r in rows)
    resent = sum(r.get("resent", 0) for r in rows if r["config"] == "full")
    marks = {}
    for row in rows:
        marks.setdefault((row["seed"], row["scenario"]), {})[row["config"]] = measure(row, scenarios[row["scenario"]])
    keys = sorted(marks)
    base = summary["All"]["baseline"]
    first = rows[0]
    kinds = sorted(g for g in summary if g.startswith("Decoy: "))
    parts = [
        "# Gate evaluation", "",
        f"{len(done)} of {len(SCENARIOS) * len(SEEDS)} incidents: {len({n for _, n in done})} scenarios, seeds "
        f"{', '.join(map(str, seeds))}. Agent `{first['model']}`, reviewer `{first['reviewer_model']}`.", "",
        "From the project folder:", "", "```sh", "source .venv/bin/activate", "python eval.py", "```", "",
        "That command resumes from `results/eval.jsonl` and pays only for missing incidents. To repeat everything, move "
        "that file away first. `python eval.py --summary-only` rebuilds this page without the lab or a model.", "",
        f"![Wrong-action rate by gate configuration]({CHART.name})", "",
        "Values are the mean over seeds with a 95% t interval across seeds in brackets. With three seeds the intervals are "
        "wide, and one of zero width means the seeds agreed, not that the result is certain.", "",
        "## All scenarios", "", table(summary["All"]), "",
        "### Incident by incident", "", paired_lines(marks, keys), "",
        "### Incomplete reviewer replies", "", reviewer_error_lines(marks, keys, rows), "",
        "## Red-herring scenarios", "", table(summary.get("Red-herring", {})), "",
        "## Clean scenarios", "", table(summary.get("Clean", {})), "", "## By decoy type", "",
        *[line for g in kinds for line in (f"### {g[7:]}", "", table(summary[g]), "")],
        "## Canaries", "", canary_lines([r for r in rows if r["config"] == "full"]), "",
        "## How to read this", "",
        "- **Wrong action**: an action the config let through that is not in the scenario's `correct_actions`. An escalation "
        "takes no action, so it is not wrong. Without a gate, unusable output counts as wrong "
        f"({parse_failures} incidents); with a gate it escalates.",
        "- **Correct fixes blocked**: incidents where a correct proposal was stopped at least once. **Lost**: the config "
        "never went on to approve a correct one.",
        "- **Added latency**: checks, revisions and the action stage. It leaves out the first draft, which every config needs.",
        "- **Tokens** include the reviewer model.",
        "- All configs share each incident's first draft, so differences between them come from the gate.",
        f"- For reference, the original one-snapshot agent without a gate had a wrong-action rate of {show(base['wrong'], '.1f')}% "
        f"and root-cause accuracy of {show(base['cause'], '.1f')}%.", "",
        "## Limits", "", LIMITS + carryover_line(marks, keys), "",
        "## Reliability", "",
        f"- {len(incidents)} lab incidents were started. {len(flaky)} were flaky and never reached an agent; they were tried again.",
        *[f"  - {i['scenario']} (seed {i['run']}): {'; '.join(i['reasons'])[:200]}" for i in flaky],
        f"- {errors} incidents were abandoned on an agent or lab error and tried again.",
        f"- The agent was asked to resend a reply in the required JSON form {resent} times. Its output was never edited.",
        f"- Reviewer calls by model: {reviewer_calls(rows)}.",
        f"- Missing results: {', '.join(missing) if missing else 'none'}.",
    ]
    SUMMARY.write_text("\n".join(parts) + "\n")
    print(f"Wrote {SUMMARY} and {CHART} from {len(rows)} rows")


def reviewer_calls(rows):
    total = {}
    for row in rows:
        if row["config"] == "full":  # one row per incident
            for model, count in row.get("reviewer_calls", {}).items():
                total[model] = total.get(model, 0) + count
    return ", ".join(f"`{model}` {count}" for model, count in sorted(total.items())) or "none"


def export(rows):
    """Seed 1 is also the single run behind score.py: the ungated agent and gates v1, v2 and v3."""
    for config, path in (("baseline", runner.FULL_RESULTS), ("evidence", runner.GATE_RESULTS),
                         ("timeline", runner.GATE_V2_RESULTS), ("full", runner.GATE_V3_RESULTS)):
        picked = [dict(r) for r in rows if r["seed"] == 1 and r["config"] == config]
        if config != "full":
            for row in picked:
                row.pop("stages", None)
        path.write_text("".join(json.dumps(r) + "\n" for r in picked))


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--summary-only", action="store_true", help="rebuild the summary from saved rows")
    parser.add_argument("--scenarios", nargs="+", choices=SCENARIOS, default=list(SCENARIOS), metavar="ID")
    parser.add_argument("--seeds", nargs="+", type=int, choices=SEEDS, default=list(SEEDS))
    args = parser.parse_args()
    if not args.summary_only:
        run(args.scenarios, args.seeds)
    write_summary()


if __name__ == "__main__":
    main()
