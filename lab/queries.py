"""Read-only queries shared by the agent's tools and the gate's replay.

Every query is bounded by a window that closed before the investigation began, and counts spans by
when they finished. The same query therefore gives the same answer later.
"""
import json
from datetime import datetime, timedelta, timezone
from urllib.parse import urlencode

from gate import SERVICES, BadQuery
from lab.fault import TRACES

EXPORT_LAG_US = 15_000_000
TOOLS = {
    "count_spans": {"service": True, "operation": True, "status": True, "start": True, "end": True, "contains": False},
    "failing_spans": {"trace_id": True},
    "list_releases": {"start": True, "end": True},
}


class Queries:
    def __init__(self, read, releases, since_us, now_us):
        self.read, self.releases = read, releases
        self.start, self.end = since_us, now_us - EXPORT_LAG_US

    def clock(self, us):
        return datetime.fromtimestamp(us / 1e6, timezone.utc).strftime("%H:%M:%S")

    def window(self):
        return self.clock(self.start), self.clock(self.end)

    def moment(self, text):
        first = datetime.fromtimestamp(self.start / 1e6, timezone.utc)
        try:
            at = datetime.combine(first.date(), datetime.strptime(text, "%H:%M:%S").time(), timezone.utc)
        except (TypeError, ValueError):
            raise BadQuery(f"time {text!r} is not HH:MM:SS") from None
        if at < first.replace(microsecond=0):
            at += timedelta(days=1)  # the run crossed midnight UTC
        us = int(at.timestamp() * 1e6)
        if not self.start - 10**6 <= us <= self.end:
            raise BadQuery(f"time {text} is outside {' to '.join(self.window())}")
        return us

    def run(self, tool, query):
        if tool not in TOOLS:
            raise BadQuery(f"{tool} is not one of {', '.join(TOOLS)}")
        fields = TOOLS[tool]
        # Models fill optional arguments with null. HolmesGPT drops those before calling the tool, so replay must too.
        query = {name: value for name, value in query.items() if value is not None or fields.get(name, True)}
        if set(query) - set(fields) or {f for f, needed in fields.items() if needed} - set(query):
            raise BadQuery(f"{tool} takes {', '.join(f if n else f + ' (optional)' for f, n in fields.items())}")
        if not all(isinstance(v, str) for v in query.values()):
            raise BadQuery("every argument must be a string")
        return getattr(self, tool)(**query)

    def count_spans(self, service, operation, status, start, end, contains=""):
        if service not in SERVICES or status not in ("ok", "error"):
            raise BadQuery("unknown service, or status is not ok or error")
        begin, finish = self.moment(start), self.moment(end)
        if begin >= finish:
            raise BadQuery("start must be before end")
        return {"count": sum(failed == (status == "error") and contains.lower() in text
                             for failed, text in self.finished(service, operation, begin, finish))}

    def finished(self, service, operation, begin, finish):
        """(failed, text) for every span of an operation that finished in [begin, finish)."""
        found = {}
        for left in range(self.start, finish, 60_000_000):
            query = dict(service=service, operation=operation, start=left, end=min(left + 60_000_000, finish), limit=1000)
            for trace in json.loads(self.read("get", "--raw", f"{TRACES}?{urlencode(query)}"))["data"] or []:
                for span in trace["spans"]:
                    if (trace["processes"][span["processID"]]["serviceName"] == service
                            and span["operationName"] == operation and span["startTime"] >= self.start
                            and begin <= span["startTime"] + span["duration"] < finish):
                        found[span["spanID"]] = (any(t["key"] == "error" and t["value"] for t in span["tags"]),
                                                 json.dumps([span["tags"], span["logs"]]).lower())
        return list(found.values())

    def error_rate(self, service, operation, begin, finish):
        """For the gate's canary, which measures live traffic after the investigation window."""
        spans = self.finished(service, operation, begin, finish)
        failed = sum(f for f, _ in spans)
        return {"failed": failed, "finished": len(spans), "error_rate": round(failed / len(spans), 4) if spans else None}

    def failing_spans(self, trace_id):
        if not trace_id or set(trace_id) - set("0123456789abcdef") or len(trace_id) > 32:
            raise BadQuery("trace_id is not a trace ID")
        trace = (json.loads(self.read("get", "--raw", f"{TRACES}/{trace_id}"))["data"] or [None])[0]
        if trace is None:
            raise BadQuery("no such trace")
        return {"failing_spans": sorted({
            f"{trace['processes'][s['processID']]['serviceName']} {s['operationName']}" for s in trace["spans"]
            if any(t["key"] == "error" and t["value"] for t in s["tags"]) and "flagd" not in s["operationName"]})}

    def list_releases(self, start, end):
        begin, finish = self.moment(start), self.moment(end)
        sets = json.loads(self.read("get", "replicasets", "-o", "json"))["items"]
        return {"releases": self.releases(sets, begin, finish)}

    def timeline(self, alert, component):
        """Facts for the gate's timeline check. The agent has no tool for this."""
        trace = json.loads(self.read("get", "--raw", f"{TRACES}/{alert['traceID']}"))["data"][0]
        spans = {s["spanID"]: s for s in trace["spans"]}
        parents = {s["spanID"]: [r["spanID"] for r in s.get("references", [])] for s in trace["spans"]}
        path, above = {alert["spanID"]}, [alert["spanID"]]
        while above:  # callers
            above = [p for sid in above for p in parents.get(sid, []) if p in spans and p not in path]
            path.update(above)
        below = {alert["spanID"]}
        while below:  # callees
            below = {sid for sid, ps in parents.items() if set(ps) & below and sid not in path}
            path |= below
        symptom = spans[alert["spanID"]]
        symptom_us = symptom["startTime"] + symptom["duration"]
        failures = []
        for left in range(self.start, symptom_us + 10**6, 60_000_000):
            query = dict(service=component, start=left, end=min(left + 60_000_000, symptom_us + 10**6),
                         tags='{"error":"true"}', limit=1000)
            for other in json.loads(self.read("get", "--raw", f"{TRACES}?{urlencode(query)}"))["data"] or []:
                failures += [s["startTime"] + s["duration"] for s in other["spans"]
                             if other["processes"][s["processID"]]["serviceName"] == component
                             and "flagd" not in s["operationName"] and s["startTime"] >= self.start
                             and any(t["key"] == "error" and t["value"] for t in s["tags"])]
        return {"on_path": any(trace["processes"][spans[sid]["processID"]]["serviceName"] == component for sid in path),
                "first_failure_us": min(failures, default=None), "symptom_us": symptom_us}
