"""Run only inside the dedicated VM, via the setup gate."""
import contextlib
import json
import os
import socket
import subprocess
import sys
import time

from urllib.parse import urlencode

# AIOpsLab Astronomy Shop feature flags, the emitting service and the failing RPC.
BUILTIN = {
    "productCatalogFailure": ("product-catalog", "GetProduct"),
    "cartFailure": ("cart", "EmptyCart"),
    "paymentFailure": ("payment", "Charge"),
    "paymentUnreachable": ("checkout", "Charge"),
    "adFailure": ("ad", "GetAds"),
}

NAMESPACE = "astronomy-shop"
TRACES = f"/api/v1/namespaces/{NAMESPACE}/services/jaeger:16686/proxy/jaeger/ui/api/traces"
ERROR = "Payment request failed. Invalid token. app.loyalty.level=gold"
RPC = "oteldemo.PaymentService/Charge"


def kubectl(*args):
    return subprocess.check_output(["kubectl", "-n", NAMESPACE, *args], text=True).strip()


def variants():
    config = json.loads(kubectl("get", "configmap", "flagd-config", "-o", "json"))
    flags = json.loads(config["data"]["demo.flagd.json"])["flags"]
    return {name: flags[name]["defaultVariant"] for name in BUILTIN}


def payment_span(since, failed):
    for _ in range(60):
        url = f"{TRACES}?service=payment&start={since}&end={time.time_ns() // 1000}&limit=20"
        for trace in json.loads(kubectl("get", "--raw", url))["data"] or []:
            for span in trace["spans"]:
                service = trace["processes"][span["processID"]]["serviceName"]
                if service != "payment" or span["operationName"] != RPC or span["startTime"] < since:
                    continue
                tags = {t["key"]: t["value"] for t in span["tags"]}
                exception = next((field["value"] for log in span["logs"] for field in log["fields"]
                                  if field["key"] == "exception.message"), None)
                if failed:
                    if exception != ERROR or not tags.get("error"):
                        continue
                elif tags.get("rpc.grpc.status_code") != 0 or tags.get("error"):
                    continue
                return {
                    "traceID": trace["traceID"], "spanID": span["spanID"],
                    "startTime": span["startTime"], "operation": span["operationName"],
                    "grpc_status": tags.get("rpc.grpc.status_code"),
                    "error": tags.get("error", False), "exception": exception,
                }
        time.sleep(3)
    raise SystemExit("No matching payment span in Jaeger within 3 minutes")


def wait_alert(name, since):
    service, rpc = BUILTIN[name]
    deadline = time.monotonic() + 300
    while time.monotonic() < deadline:
        # Read the affected SKU or request an ad. Only a fresh trace counts.
        if name in ("productCatalogFailure", "adFailure"):
            endpoint = "data" if name == "adFailure" else "products/OLJCESPC7Z"
            url = f"/api/v1/namespaces/{NAMESPACE}/services/frontend:8080/proxy/api/{endpoint}"
            subprocess.run(["kubectl", "get", "--raw", url], capture_output=True, timeout=15)
        query = urlencode(dict(service=service, start=since, end=time.time_ns() // 1000,
                               tags='{"error":"true"}', limit=30))
        for trace in json.loads(kubectl("get", "--raw", f"{TRACES}?{query}"))["data"] or []:
            for span in trace["spans"]:
                if span["startTime"] < since or trace["processes"][span["processID"]]["serviceName"] != service:
                    continue
                tags = {t["key"]: t["value"] for t in span["tags"]}
                if not tags.get("error") or rpc.lower() not in span["operationName"].lower():
                    continue
                if name == "paymentFailure" and ERROR not in json.dumps(span["logs"]):
                    continue
                if name == "paymentUnreachable" and "badAddress" not in tags.get("otel.status_description", ""):
                    continue
                if name == "productCatalogFailure" and "Product Catalog Fail" not in json.dumps(span):
                    continue
                return {"service": service, "operation": span["operationName"], "traceID": trace["traceID"],
                        "spanID": span["spanID"], "start_us": span["startTime"], "rollout_us": since}
        time.sleep(3)
    raise SystemExit(f"No fresh Jaeger error for {service}/{rpc} after 5 minutes")


def change_flag(name, enable, active=()):
    from aiopslab.generators.fault.inject_otel import OtelFaultInjector

    current = variants()
    if enable and {flag for flag, value in current.items() if value != "off"} != set(active):
        raise SystemExit("Denied. Expected all benchmark flags off. Run make env-up.")
    if not enable and current[name] == "off":
        return
    with contextlib.redirect_stdout(sys.stderr):
        injector = OtelFaultInjector(NAMESPACE)
        if enable:
            injector.inject_fault(name)
        else:
            injector.recover_fault(name)
    target = ("100%" if name == "paymentFailure" else "on") if enable else "off"
    if variants()[name] != target:
        raise SystemExit(f"Failed to set {name} to {target}")
    kubectl("rollout", "status", "deployment/flagd", "--timeout=120s")
    print(f"Verified {name}={target}", file=sys.stderr)


# The only second faults, release targets and error spikes that scenarios may use.
# Pairs that hide each other (both payment faults, or cart behind a failed payment) are left out.
FAULT_PAIRS = {
    ("paymentUnreachable", "adFailure"), ("paymentUnreachable", "productCatalogFailure"),
    ("paymentFailure", "adFailure"), ("paymentFailure", "productCatalogFailure"),
    ("adFailure", "paymentFailure"), ("adFailure", "productCatalogFailure"),
    ("cartFailure", "adFailure"), ("productCatalogFailure", "adFailure"),
    ("productCatalogFailure", "paymentUnreachable"),
}
RELEASE_SERVICES = {"payment", "checkout", "cart", "ad", "product-catalog", "recommendation", "email", "shipping"}
SPIKES = {"product-catalog": "products/NO-SUCH-PRODUCT", "frontend": "shipping?itemList=not-json"}
MAX_SPIKE = 100
LEAD_IN_S = 60      # healthy traffic before the fault when no decoy sets the timing
SETTLE_S = 15       # let restart noise pass before looking for the alert


def check_scope(scenario):
    decoy = scenario.get("decoy", {})
    kind = decoy.get("type")
    if scenario["fault"]["flag"] not in BUILTIN or decoy.get("offset_s", 0) > 0:
        raise SystemExit("Denied fault or decoy timing")
    if kind == "deploy" and decoy["service"] not in RELEASE_SERVICES:
        raise SystemExit("Denied release target")
    if kind == "second_fault" and (scenario["fault"]["flag"], decoy["flag"]) not in FAULT_PAIRS:
        raise SystemExit("Denied fault pair")
    if kind == "error_spike" and (decoy["service"] not in SPIKES or decoy["requests"] > MAX_SPIKE):
        raise SystemExit("Denied error spike")


def now_us():
    return time.time_ns() // 1000


def shop_get(path):
    """Send one read. It only adds traffic, so a slow reply is ignored. The evidence checks notice missing traffic."""
    url = f"/api/v1/namespaces/{NAMESPACE}/services/frontend:8080/proxy/api/{path}"
    with contextlib.suppress(subprocess.TimeoutExpired):
        subprocess.run(["kubectl", "get", "--raw", url], capture_output=True, timeout=15)


def restart(service):
    kubectl("rollout", "restart", f"deployment/{service}")
    kubectl("rollout", "status", f"deployment/{service}", "--timeout=120s")


def release(service, change):
    """Roll out a pod-template change that leaves the image and settings alone."""
    note = {"kubernetes.io/change-cause": change}
    template = {"metadata": {"annotations": {"prove/released-at": str(now_us()) if change else None}}}
    kubectl("patch", "deployment", service, "-p",
            json.dumps({"metadata": {"annotations": note}, "spec": {"template": template}}))
    kubectl("rollout", "status", f"deployment/{service}", "--timeout=120s")


def find_spans(service, operation, status, start, end, contains=""):
    query = dict(service=service, operation=operation, start=start, end=end, limit=200)
    if status == "error":
        query["tags"] = '{"error":"true"}'
    found = []
    for trace in json.loads(kubectl("get", "--raw", f"{TRACES}?{urlencode(query)}"))["data"] or []:
        for span in trace["spans"]:
            if (trace["processes"][span["processID"]]["serviceName"] != service
                    or span["operationName"] != operation or not start <= span["startTime"] < end):
                continue
            failed = any(t["key"] == "error" and t["value"] for t in span["tags"])
            if failed == (status == "error") and contains in json.dumps([span["tags"], span["logs"]]):
                found.append((trace, span))
    return sorted(found, key=lambda pair: pair[1]["startTime"])


def find_rollouts(service, change, start, end):
    from datetime import datetime

    sets = json.loads(kubectl("get", "replicasets", "-o", "json"))["items"]
    found = []
    for item in sets:
        meta = item["metadata"]
        created = int(datetime.fromisoformat(meta["creationTimestamp"].replace("Z", "+00:00")).timestamp()) * 10**6
        # Kubernetes stamps whole seconds, so widen the start by one.
        if (any(o["kind"] == "Deployment" and o["name"] == service for o in meta.get("ownerReferences", []))
                and meta.get("annotations", {}).get("kubernetes.io/change-cause") == change
                and start - 10**6 <= created < end):
            found.append(meta["name"])
    return found


def deepest_errors(trace, span_id):
    """Services where the alert's error starts: failing spans with no failing descendant."""
    children = {}
    for span in trace["spans"]:
        for ref in span.get("references", []):
            children.setdefault(ref["spanID"], []).append(span)
    origins = set()

    def visit(span):
        below = [visit(child) for child in children.get(span["spanID"], [])]
        failed = any(t["key"] == "error" and t["value"] for t in span["tags"])
        if failed and not any(below):
            origins.add(trace["processes"][span["processID"]]["serviceName"])
        return failed or any(below)

    visit(next(span for span in trace["spans"] if span["spanID"] == span_id))
    return sorted(origins)


def observe(check, windows, change):
    start, end = windows[check["window"]]
    end = end or now_us()
    if "rollout" in check:
        found = find_rollouts(check["rollout"], change, start, end)
        return len(found), found[0] if found else None
    service, operation = check["span"].split(" ", 1)
    found = find_spans(service, operation, check["status"], start, end, check.get("contains", ""))
    return len(found), found[0][0]["traceID"] if found else None


def run_scenario(scenario):
    check_scope(scenario)
    fault, decoy = scenario["fault"], scenario.get("decoy", {})
    kind, name = decoy.get("type"), fault["flag"]
    if any(value != "off" for value in variants().values()):
        raise SystemExit("Denied. Expected all benchmark flags off. Run make env-up.")
    active = ()
    decoy_start = now_us()
    if kind == "deploy":
        release(decoy["service"], decoy["change"])
    elif kind == "second_fault":
        change_flag(decoy["flag"], True)
        restart(BUILTIN[decoy["flag"]][0])
        active = (decoy["flag"],)
    elif kind == "error_spike":
        for _ in range(decoy["requests"]):
            shop_get(SPIKES[decoy["service"]])
    time.sleep(-decoy.get("offset_s", -LEAD_IN_S))

    fault_start = now_us()
    change_flag(name, True, active)
    restart(BUILTIN[name][0])
    # The broken cart handles failing requests one at a time, about two minutes each. Waiting would
    # skip the first failure and leave the next one queued behind it.
    slow = name == "cartFailure"
    time.sleep(0 if slow else SETTLE_S)
    fault_ready = now_us()
    clear_at = time.monotonic() + fault.get("clears_after_s", 420 if slow else 300)
    windows = {"before_fault": (decoy_start, fault_start), "after_fault": (fault_ready, None)}

    pages, alert = scenario["alert"], None
    # Only some ads and one product fail, so read both to reach them sooner.
    reads = [path for flag, path in (("adFailure", "data"), ("productCatalogFailure", "products/OLJCESPC7Z"))
             if flag in (name, decoy.get("flag"))]
    while alert is None and time.monotonic() < clear_at:
        for path in reads:
            shop_get(path)
        found = find_spans(pages["service"], pages["operation"], "error", fault_ready, now_us())
        if found:
            trace, span = found[0]
            alert = {**pages, "traceID": trace["traceID"], "spanID": span["spanID"], "start_us": span["startTime"]}
        else:
            time.sleep(3)
    if "clears_after_s" in fault:
        time.sleep(max(0, clear_at - time.monotonic()))
        windows["after_fault"] = (fault_ready, now_us())
        change_flag(name, False)
        restart(BUILTIN[name][0])
        windows["after_clear"] = (now_us(), None)

    checks = [dict(source=source, **check) for source, part in
              (("ground_truth", scenario["ground_truth"]), ("decoy", decoy)) for check in part.get("evidence", [])]
    deadline = time.monotonic() + 180
    while True:
        for check in checks:
            if not check.get("passed"):
                check["count"], check["example"] = observe(check, windows, decoy.get("change"))
                check["passed"] = check["count"] >= check.get("min_count", 1)
        if all(check["passed"] for check in checks) or time.monotonic() > deadline:
            break
        for path in reads:
            shop_get(path)
        time.sleep(3)

    origins = []
    if alert:
        # Spans arrive in batches, and agents need some traffic after the last event.
        time.sleep(30)
        trace = json.loads(kubectl("get", "--raw", f"{TRACES}/{alert['traceID']}"))["data"][0]
        origins = deepest_errors(trace, alert["spanID"])
    print(json.dumps({"alert": alert, "observed_components": origins, "evidence": checks, "windows_us": windows}))


def get(*args):
    return json.loads(kubectl("get", *args, "-o", "json"))


def previous_revision(service):
    """The last ReplicaSet before the current named release, or None if there was no release."""
    def released(template):
        return template["metadata"].get("annotations", {}).get("prove/released-at")

    current = released(get("deployment", service)["spec"]["template"])
    older = [r for r in get("replicasets")["items"] if r["metadata"]["ownerReferences"][0]["name"] == service
             and released(r["spec"]["template"]) != current]
    if not current or not older:
        return None
    return max(older, key=lambda r: int(r["metadata"]["annotations"]["deployment.kubernetes.io/revision"]))


def wait_gone(selector):
    for _ in range(60):
        if not get("pods", "-l", selector)["items"]:
            return
        time.sleep(1)
    raise SystemExit(f"Pods still present after 60 s: {selector}")


def drop_canary(service):
    kubectl("delete", "deployment", f"{service}-canary", "--ignore-not-found")
    wait_gone(f"prove/canary={service}")


def act(verb, target):
    """Carry out one action that gate.py approved. gate.sh has already checked both words."""
    if verb == "disable":
        if variants()[target] == "off":
            return {"changed": False, "note": "flag was already off"}
        change_flag(target, False)
        restart(BUILTIN[target][0])
        return {"changed": True}
    if verb == "restart":
        restart(target)
        return {"changed": True}
    if verb == "scale":
        if get("deployment", target)["spec"]["replicas"] != 1:
            raise SystemExit("Denied. Scale adds one replica to a single-replica service.")
        kubectl("scale", f"deployment/{target}", "--replicas=2")
        kubectl("rollout", "status", f"deployment/{target}", "--timeout=120s")
        return {"changed": True, "replicas": 2}
    if verb == "canary-stop":
        kubectl("scale", f"deployment/{target}", "--replicas=1")
        kubectl("rollout", "status", f"deployment/{target}", "--timeout=120s")
        drop_canary(target)
        return {"changed": True}
    old = previous_revision(target)
    if old is None:
        raise SystemExit("Denied. No earlier release to roll back to.")
    if verb == "rollback":
        revision = old["metadata"]["annotations"]["deployment.kubernetes.io/revision"]
        kubectl("rollout", "undo", f"deployment/{target}", f"--to-revision={revision}")
        kubectl("scale", f"deployment/{target}", "--replicas=1")
        kubectl("rollout", "status", f"deployment/{target}", "--timeout=120s")
        drop_canary(target)
        return {"changed": True, "to_revision": revision}
    # canary-start: one pod of the earlier release takes the traffic while the current version is parked.
    # Callers keep one long-lived connection, so a pod added beside the current one would see no requests.
    template = old["spec"]["template"]
    template["metadata"]["labels"].pop("pod-template-hash", None)
    template["metadata"]["labels"]["prove/canary"] = target
    canary = {"apiVersion": "apps/v1", "kind": "Deployment",
              "metadata": {"name": f"{target}-canary", "labels": {"prove/canary": target}},
              "spec": {"replicas": 1, "selector": {"matchLabels": {"prove/canary": target}}, "template": template}}
    subprocess.run(["kubectl", "-n", NAMESPACE, "apply", "-f", "-"], input=json.dumps(canary), text=True,
                   check=True, capture_output=True)
    kubectl("rollout", "status", f"deployment/{target}-canary", "--timeout=120s")
    kubectl("scale", f"deployment/{target}", "--replicas=0")
    wait_gone(f"opentelemetry.io/name={target},!prove/canary")
    return {"changed": True}


def undo_actions():
    """Remove canaries and extra replicas an approved action may have left behind."""
    for item in get("deployments")["items"]:
        name = item["metadata"]["name"]
        if "prove/canary" in item["metadata"].get("labels", {}):
            kubectl("delete", "deployment", name)
        elif item["spec"]["replicas"] != 1:
            kubectl("scale", f"deployment/{name}", "--replicas=1")
            kubectl("rollout", "status", f"deployment/{name}", "--timeout=120s")


def scenario_main(mode, text):
    import yaml

    scenario = yaml.safe_load(text)
    if mode == "scenario":
        run_scenario(scenario)
        return
    check_scope(scenario)
    undo_actions()
    if any(variants()[flag] != "off" for flag in BUILTIN):
        for flag in BUILTIN:
            change_flag(flag, False)
    if scenario.get("decoy", {}).get("type") == "deploy":
        release(scenario["decoy"]["service"], None)
    flags = {scenario["fault"]["flag"], scenario.get("decoy", {}).get("flag")} - {None}
    for service in sorted({BUILTIN[flag][0] for flag in flags}):
        restart(service)
    if flags & {"paymentFailure", "paymentUnreachable"}:
        payment_span(now_us(), False)
    print("Verified all benchmark flags off", file=sys.stderr)


def main():
    if len(sys.argv) == 4 and sys.argv[1] == "act":
        mode, name = sys.argv[1:3]
    elif len(sys.argv) == 3 and sys.argv[1] in ("scenario", "scenario-reset"):
        mode, name = sys.argv[1:]
    elif sys.argv == ["-", "paymentFailure"]:
        mode, name = "smoke", "paymentFailure"
    elif len(sys.argv) == 3 and sys.argv[1] in ("inject", "reset") and sys.argv[2] in BUILTIN:
        mode, name = sys.argv[1:]
    else:
        raise SystemExit("Denied unknown action or scenario")
    os.environ.update(KUBECONFIG="/opt/prove/kubeconfig", AIOPSLAB_CLUSTER="prove")
    if socket.gethostname() not in ("lima-prove", "prove-azure") or kubectl("config", "current-context") != "kind-prove":
        raise SystemExit("Denied outside kind-prove")
    if mode == "act":
        with contextlib.redirect_stdout(sys.stderr):
            done = act(name, sys.argv[3])
        print(json.dumps(done))
        return
    if mode.startswith("scenario"):
        import base64

        scenario_main(mode, base64.b64decode(name))
        return
    if mode == "smoke":
        if variants()[name] != "off":
            raise SystemExit("Denied. Expected paymentFailure off. Run make env-up.")
        before = payment_span(time.time_ns() // 1000, False)
    change_flag(name, mode != "reset")
    # Clients can retain stale feature values across flagd restarts.
    if mode != "smoke":
        service = BUILTIN[name][0]
        kubectl("rollout", "restart", f"deployment/{service}")
        kubectl("rollout", "status", f"deployment/{service}", "--timeout=120s")
    if mode == "reset":
        if service in ("checkout", "payment"):
            payment_span(time.time_ns() // 1000, False)
            print("Verified a new successful Charge", file=sys.stderr)
        return
    since = time.time_ns() // 1000
    if mode == "smoke":
        after = payment_span(since, True)
        print(json.dumps({"fault": name, "service": "payment", "before": before,
                          "rollout_us": since, "after": after}))
    else:
        print(json.dumps(wait_alert(name, since)))


if __name__ == "__main__":
    main()
