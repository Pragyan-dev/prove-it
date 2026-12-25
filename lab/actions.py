"""The hands of gate.py: snapshots, measurements and approved actions. Nothing else may call act()."""
import json
import subprocess
import time
from pathlib import Path

from lab.queries import EXPORT_LAG_US

ARTIFACTS = Path("artifacts")


class Lab:
    def __init__(self, queries, run_id):
        self.queries, self.dir = queries, ARTIFACTS / run_id
        self.dir.mkdir(parents=True, exist_ok=False)
        self.count = 0

    def now_us(self):
        return time.time_ns() // 1000

    def wait(self, seconds):
        time.sleep(seconds + EXPORT_LAG_US / 1e6)

    def error_rate(self, *args):
        return self.queries.error_rate(*args)

    def save(self, name, value):
        self.count += 1
        (self.dir / f"{self.count:02}_{name}").write_text(json.dumps(value, indent=2) + "\n")

    def has_earlier_release(self, service):
        found = self.queries.releases(json.loads(self.queries.read("get", "replicasets", "-o", "json"))["items"],
                                      self.queries.start)
        return any(release["service"] == service for release in found)

    def snapshot(self, service):
        """Save pod state, events and logs. A failure here stops the action."""
        self.count += 1
        folder = self.dir / f"{self.count:02}_snapshot_{service}"
        folder.mkdir()
        read = self.queries.read
        pods = json.loads(read("get", "pods", "-l", f"opentelemetry.io/name={service}", "-o", "json"))
        if not pods["items"]:
            raise RuntimeError(f"no pods found for {service}")
        (folder / "pods.json").write_text(json.dumps(pods, indent=2))
        for kind in ("deployment", "replicasets", "events"):
            (folder / f"{kind}.json").write_text(read("get", kind, *([service] if kind == "deployment" else []), "-o", "json"))
        for pod in pods["items"]:
            name = pod["metadata"]["name"]
            (folder / f"{name}.log").write_text(read("logs", name, "--all-containers", "--timestamps", "--tail=5000"))
            if any(c["restartCount"] for c in pod["status"].get("containerStatuses", [])):
                (folder / f"{name}.previous.log").write_text(read("logs", name, "--previous", "--timestamps", "--tail=5000"))
        return {"path": str(folder), "files": sorted(f.name for f in folder.iterdir())}

    def act(self, verb, target):
        done = subprocess.run(["bash", "lab/gate.sh", "act", verb, target], capture_output=True, text=True, timeout=400)
        if done.returncode:
            raise RuntimeError(f"{verb} {target}: {done.stderr.strip()[-300:]}")
        return json.loads(done.stdout)
