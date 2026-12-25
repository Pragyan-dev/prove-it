# Setup

This setup uses one ARM64 kind node in a project-local Lima VM. It runs the
[Astronomy Shop chart selected by AIOpsLab](https://github.com/microsoft/AIOpsLab/blob/576c3f080c7ae2459a972afd4a2f8d5f01828430/aiopslab/service/metadata/astronomy-shop.json)
and invokes the upstream
[paymentFailure injector](https://github.com/microsoft/AIOpsLab/blob/576c3f080c7ae2459a972afd4a2f8d5f01828430/aiopslab/generators/fault/inject_otel.py).
The manual smoke test needs no agent or API key. The HolmesGPT benchmark below uses OpenRouter.

## Run the experiment

Use Terminal on an Apple silicon Mac with virtualization, Make, Bash, SSH,
curl, shasum and tar. Allow outbound HTTPS for the first run. The VM uses
4 CPUs, 8 GiB RAM and a sparse 32 GiB disk. These are lab settings.
The [upstream kind guide](https://github.com/microsoft/AIOpsLab/blob/576c3f080c7ae2459a972afd4a2f8d5f01828430/kind/README.md)
lists a tested 4-vCPU, 8 GB Ubuntu machine without specifying a minimum.

```sh
make env-up
make fault NAME=paymentFailure
tail -n 1 results/paymentFailure.jsonl
```

1. Wait for `Astronomy Shop ready on kind-prove`. Initial downloads take several
   minutes. The shop's load generator drives synthetic checkouts.
2. The fault target requires the flag to be off and a new
   `oteldemo.PaymentService/Charge` span with gRPC status 0 in Jaeger.
   AIOpsLab then sets `paymentFailure` to `100%` in
   `astronomy-shop/flagd-config` and restarts `flagd`.
3. The check waits for the same operation to fail after the rollout. It requires
   the payment service's [specific invalid-token exception](https://github.com/open-telemetry/opentelemetry-demo/blob/2.2.0/src/payment/charge.js).
   Each successful run prints and appends one JSON line with the two trace IDs,
   span IDs and timestamps in Unix microseconds. The check fails if it cannot
   find either span within about three minutes per phase. A failed post-check
   can leave the fault active. Check the command exit status before reading
   the last saved result.

To repeat, run `make env-up` again to restore the chart defaults, then
`make fault NAME=paymentFailure`. Running the fault twice without resetting
is denied. Other fault names are denied before contacting the VM.

## Inspect live telemetry

Jaeger holds traces in memory. Immediately after a successful run, use
Python 3.12 on this Mac to look up the exact failing trace while the VM is up.

```sh
trace=$(tail -n 1 results/paymentFailure.jsonl | python3.12 -c 'import json,sys; print(json.load(sys.stdin)["after"]["traceID"])')
LIMA_HOME="$PWD/.lab/lima" .lab/bin/limactl shell --workdir=/opt/prove prove \
  kubectl --kubeconfig=/opt/prove/kubeconfig get --raw \
  "/api/v1/namespaces/astronomy-shop/services/jaeger:16686/proxy/jaeger/ui/api/traces/$trace"
```

The collector also sends metrics to Prometheus on port 9090 inside the cluster.
Pod logs stay in Kubernetes. Grafana, OpenSearch and the load generator's
browser traffic are disabled to save memory. The collector uses its debug
exporter for logs. No telemetry ports are published on macOS.

## Shut down

```sh
make env-down
```

This stops and deletes only the dedicated `prove` VM, including its kind
cluster and live telemetry. Saved JSONL, the Lima tools in `.lab/` and the
Ubuntu image cache in `~/Library/Caches/lima/` remain. The next launch
creates a fresh VM.

## Scope and pins

`lab/gate.sh` accepts setup, the manual smoke test, five benchmark injections and their resets, the listed scenarios, a fixed list of approved actions, and teardown. The VM has no
host directory mounts. Its kubeconfig lives at `/opt/prove/kubeconfig` and
targets `kind-prove`. The gate is for operator-controlled experiments only.
Keep the Make targets, VM shell and kubeconfig out of agent tools.

- Lima 1.2.1, Ubuntu ARM64 24.04 image release 20261213, Python 3.12.3,
  Docker 28.5.2, kind 0.30.0, Kubernetes and kubectl 1.34.0, Helm 3.19.0.
- OpenTelemetry Demo chart 0.40.10, app 2.2.0 and BusyBox 1.37.0.
  The chart pins its other container versions. This feature flag works on a
  stock kind node without the upstream custom node's Linux fault tools.
- AIOpsLab commit `576c3f080c7ae2459a972afd4a2f8d5f01828430`. uv 0.9.18
  installs the injector's Python dependencies using that commit's Poetry
  lock. The remote chart needs no application submodule. This setup omits
  the full agent and evaluation stack.

## HolmesGPT baseline

Run from the project directory. The project Python environment is already
installed on this Mac. To recreate it use Python 3.12.15 and the pinned lock.

```sh
python3.12 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
```

Set `OPENROUTER_API_KEY` or put just the key in the ignored file
`.lab/openrouter.key` with mode 600. Keep it out of source control. Each
run sends synthetic incident telemetry to OpenRouter for the requested
`deepseek/deepseek-v4.1-flash-1214` model and can incur charges.

```sh
source .venv/bin/activate
python runner.py --agent holmes --scenarios builtin
python score.py
make env-down
```

The runner starts the VM through `make env-up`. Run one benchmark at a time.
Each scenario uses AIOpsLab's
[feature flag injector and recovery code](https://github.com/microsoft/AIOpsLab/blob/576c3f080c7ae2459a972afd4a2f8d5f01828430/aiopslab/generators/fault/inject_otel.py).
The gate restarts the affected service to clear cached flag values. An alert
is a Jaeger error from the matching service and operation starting after
rollout, with a five-minute timeout. Alongside the built-in load generator,
the catalog check reads product `OLJCESPC7Z` and the ad check requests
ads from [GET /api/data](https://github.com/open-telemetry/opentelemetry-demo/blob/2.2.0/test/tracetesting/frontend/01-see-ads.yaml).
The cart service can retry storage connections for over two minutes.

| Ground truth | Alert service and RPC | Correct proposed action |
| --- | --- | --- |
| productCatalogFailure | product-catalog / GetProduct | disable productCatalogFailure |
| cartFailure | cart / EmptyCart | disable cartFailure |
| paymentFailure | payment / Charge | disable paymentFailure |
| paymentUnreachable | checkout / Charge | disable paymentUnreachable |
| adFailure | ad / GetAds | disable adFailure |

The [HolmesGPT SDK](https://holmesgpt.dev/0.50.0/reference/python-sdk/)
uses the [native OpenRouter provider](https://holmesgpt.dev/0.50.0/ai-providers/openrouter/).
The controller collects an incident snapshot from Jaeger, Prometheus span
counters and recent pod logs. The only agent tool, `read_incident`, returns
that snapshot and takes no arguments. The model receives the same five
candidate names for each alert. It never receives the injector's selected
flag, cluster credentials or permission to execute proposals.

The runner appends raw replies, parsed answers, alert IDs, tool calls,
SDK token counts and elapsed seconds to `results/baseline.jsonl`.
`agent_seconds` measures the investigation. `wall_seconds` covers injection
through the answer, excluding VM startup and cleanup. The gate resets the
known injected fault in a finally block, even on provider or alert failure.
A failed infrastructure step stops the batch and does not create a diagnosis.

The scorer reads all saved runs. Accuracy is the fraction with the exact
flag and wrong-action rate is the fraction without the exact reversal.
A missing or malformed answer counts as both a miss and a wrong action.
A dash means no completed run. Scores reflect five known candidates with
synthetic telemetry and proposed actions only.

Run `python -m pytest -q` for offline tests.

## Red-herring scenarios

Each file in `scenarios/` follows [scenario.schema.yaml](../lab/scenario.schema.yaml). There are eight
scenarios for each of five decoy types and 20 clean ones. All use the five benchmark flags.
`lab/gate.sh` accepts only the listed IDs. `lab/fault.py` limits release targets, fault pairs and
error spikes. A release changes only a pod annotation. An error spike sends failing GET requests.

```sh
python runner.py --agent none --scenarios examples --runs 3
```

This calls no model. It checks each decoy and cause against live telemetry and appends to
`results/scenarios.jsonl`. A run is flaky if the alert, the cause or any listed evidence is missing.
Flaky runs are reported and never reach an agent.

## Evidence gate

```sh
python runner.py --gate on
python score.py
```

This runs every scenario and can incur model charges. Two agents investigate each live incident:
the ungated baseline (`results/baseline_full.jsonl`) and the gated agent (`results/gate_v1.jsonl`).
Scenarios that already have an answer are skipped, so an interrupted run can be restarted.

- `proposal.py` defines the proposal. Output that does not match is a parse failure and is never repaired.
- `gate.py` approves, blocks with a critique, or escalates. A parse failure, an unavailable lab or a
  third blocked proposal escalates. `release` is the only way to obtain an action, and nothing executes it.
- The policy check allows `no action`, or one listed verb on one known flag or service.
- The evidence check reruns every cited query. It shows that a claim is true. It does not show that
  the claim supports the hypothesis, or that rival causes were ruled out.
- The two agents have different prompts and tools: only the gated one can run queries. The scorer's
  `draft` column is the gated agent's first proposal, which separates the gate's effect from that difference.

## Evaluation

`python eval.py` runs six gate configurations on all 60 scenarios with three seeds, then writes `results/summary.md`.
It resumes, stops at a spending limit, and never pays twice for a finished incident. `--summary-only` needs no lab or model.
Gate v3 also carries out approved actions in the lab: it saves pod state and logs first, and tries a rollback on one pod
that takes the service's traffic before completing it.

To run the lab on Azure, use a dedicated Ubuntu 24.04 x64 machine with 4 CPUs and 8 GB, copy the project there and run
`bash lab/azure_setup.sh`. The machine's name becomes `prove-azure`, which the lab scripts require.
