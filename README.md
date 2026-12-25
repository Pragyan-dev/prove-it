# Prove It

**An AI agent that fixes production incidents should have to prove its diagnosis before it acts. This is a gate that makes it, and an honest test of how much that helps.**

https://github.com/user-attachments/assets/733bbd85-c822-42a0-aed3-bc512fe64760

*The dark screen partway through shows real output from `scripts/demo.sh --recorded`, trimmed to fit. The speech bubbles are shorthand.*

| | No gate | Full gate |
| --- | ---: | ---: |
| Wrong actions let through | 27.2% | 21.7% |
| Wrong actions on incidents with a red herring | 33.3% | 26.7% |
| Correct root cause | 91.7% | 99.4% |
| Correct fixes stopped at least once | 0.0% | 22.2% |
| Correct fixes lost for good | 0.0% | 10.6% |

**The gate helps a little and costs something.** Across 180 live incidents it prevented 10 wrong actions and caused no new ones, but it
also lost 19 correct fixes. The confidence intervals are wide. See the [full results](results/summary.md) and
[five cases where the gate got it wrong](docs/failures.md).

## Quickstart

```sh
git clone https://github.com/Pragyan-dev/prove-it && cd prove-it
python3.12 -m venv .venv && .venv/bin/python -m pip install -r requirements.txt
make env-up
OPENROUTER_API_KEY=<your key> scripts/demo.sh
```

The demo needs an Apple silicon Mac with room for a small virtual machine, and makes a few paid model calls. The
[setup guide](docs/setup.md) has the requirements and a Linux route. To see a recorded run with no lab, key or cost, skip the last two
lines and run `scripts/demo.sh --recorded`. When you finish, `make env-down` deletes the lab.

In the demo, a harmless release goes out just before an unrelated fault. The agent usually blames the release. The gate tries the
rollback on one pod, sees that nothing improves, undoes it and sends the result back. The agent is a live model, so the ending can
differ. The script tells you which ending you got.

## How it works

```mermaid
flowchart TD
    S[Scenario file] -->|fault and decoy| L[Lab: a demo shop on Kubernetes]
    L -->|alert| A[Agent with read-only tools]
    A -->|proposal: cause, evidence, action, expected effect| P{Policy: one allowed action?}
    subgraph Gate
        P --> E{Evidence: do the cited queries replay?}
        E --> R{Rivals: does another cause fit as well?}
        R --> T{Timeline: did the blamed service fail first, on this path?}
        T --> N[Snapshot pod state and logs]
        N --> C{Canary: does one pod behave as predicted?}
    end
    C -->|yes| X[Carry out the action in the lab]
    Gate -->|blocked: critique, then revise| A
    Gate -->|still blocked, or a check cannot run| H[Hand over to a person]
```

- All the checks run on every proposal, so each one's catches can be counted.
- A second model, different from the agent's, proposes and judges the rival causes.
- Only a rollback has a canary. Other actions have no partial version, and the gate records that it skipped the test.
- The agent never touches the lab. Only `gate.py` can carry out an action, through a fixed list in `lab/gate.sh`.

## Add a scenario

1. Copy a file in `scenarios/`, for example [innocent_deploy.yaml](scenarios/innocent_deploy.yaml), and give it a new name and matching `id`.
2. Set the fault, the decoy, the true cause, and the right and wrong actions. The [schema](lab/scenario.schema.yaml) explains each field.
3. Under `evidence`, list what telemetry must show. A run that does not show it is reported as flaky and never reaches an agent.
4. Add the name to the `scenarios` list in [lab/gate.sh](lab/gate.sh). New fault pairs or release targets also need adding to `lab/fault.py`.
5. Check it without a model: `.venv/bin/python runner.py --agent none --scenarios <id>`.

The tests expect the published mix of scenarios, so update `test_scenarios.py` if you change it.

## Limitations

- **This is one demo application with a handful of fault types.** The clean scenarios cover only six distinct setups. Real incidents are harder.
- **The agent gets hints.** Its prompt lists the feature flags, and some of their names suggest the cause.
- **Escalating never counts as a mistake.** Read the wrong-action rate together with the correct fixes lost.
- **The canary is barely tested.** Only 5 ran, some on a single request, and a rollback was never the right fix.
- **The gate does not check whether a fault is still active.** When a fault had already cleared, the full gate still let a wrong action
  through 79.2% of the time.
- **Some correct fixes were lost to our own bug.** In 14 incidents the reviewer model's reply was incomplete and was not retried.
- **Some incidents were not isolated.** In 19 of them, telemetry still held failures from the incident before.
- **Results belong to the two models tested.** The summary names them. Another agent or reviewer could do better or worse.
- **Do not point this at a real system.** It is a research lab, not a production safety control.

## License

[MIT](LICENSE)
