"""Deploy / roll back the test app. Standard library only.

Safety:
- only versions in ALLOWED are accepted (exact string match, checked before anything runs)
- the target is fixed: compose project "testapp" from testapp/compose.yaml, container "testapp".
  No container name, file or command comes from the caller.
- commands run without a shell (argument lists), with a timeout.
Every deploy/rollback appends one JSON line to var/deploy_history.jsonl (readable by agents
through the logs MCP, so it never names the v2 fault). The fault for v2 comes from
var/testapp_fault, written only by the orchestrator; agents cannot choose it.
Whether the release is healthy is decided by the Zabbix agent (SPEC D2); this module records
only that the container started and one /health snapshot.
"""
from __future__ import annotations

import json
import os
import subprocess
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Callable

ALLOWED = ("v1", "v2")
PROJECT = "testapp"
CONTAINER = "testapp"
REPO_ROOT = Path(__file__).resolve().parents[1]
COMPOSE_FILE = REPO_ROOT / "testapp" / "compose.yaml"
HISTORY = REPO_ROOT / "var" / "deploy_history.jsonl"
FAULT_FILE = REPO_ROOT / "var" / "testapp_fault"
FAULTS = ("config", "batch", "none")
KST = timezone(timedelta(hours=9))
CMD_TIMEOUT_S = 120

HEALTH_PROBE = ("import urllib.request,urllib.error\n"
                "try:\n"
                "    print(urllib.request.urlopen('http://127.0.0.1:8000/health',timeout=3).status)\n"
                "except urllib.error.HTTPError as e:\n"
                "    print(e.code)\n")

Runner = Callable[[list[str], dict[str, str] | None], subprocess.CompletedProcess]


class DeployError(Exception):
    pass


IMAGE_LABEL = "testapp.commit"
IMAGE_SOURCES = ("testapp/app.py", "testapp/Dockerfile")  # what goes into the image


def _git(args: list[str]) -> subprocess.CompletedProcess:
    return subprocess.run(["git", "-C", str(REPO_ROOT), *args], capture_output=True, text=True,
                          timeout=30, check=False)


def _default_runner(cmd: list[str], extra_env: dict[str, str] | None = None) -> subprocess.CompletedProcess:
    env = {**os.environ, **(extra_env or {})}
    return subprocess.run(cmd, env=env, capture_output=True, text=True, timeout=CMD_TIMEOUT_S, check=False)


def validate(version: str) -> str:
    if version not in ALLOWED:
        raise DeployError(f"version must be one of {', '.join(ALLOWED)} (got {version!r})")
    return version


class Deployer:
    def __init__(self, runner: Runner = _default_runner, history: Path = HISTORY,
                 sleep: Callable[[float], None] = time.sleep, fault_file: Path | None = None) -> None:
        self.run, self.history, self.sleep = runner, history, sleep
        self.fault_file = fault_file if fault_file is not None else FAULT_FILE

    def _fault(self) -> str:
        if not self.fault_file.exists():
            return "config"
        fault = self.fault_file.read_text(encoding="utf-8").strip()
        if fault not in FAULTS:
            raise DeployError(f"{self.fault_file.name} must contain one of {', '.join(FAULTS)}")
        return fault

    # ---- queries ------------------------------------------------------------
    def image_freshness(self, git: Callable[[list[str]], subprocess.CompletedProcess] = _git) -> dict:
        """Is each image built from the current code? scripts/build-testapp.sh labels images with
        the commit they were built from. An image is fresh when the label is a known commit and
        the image sources (app.py, Dockerfile) are unchanged between it and the working tree."""
        dirty = git(["status", "--porcelain", "--", *IMAGE_SOURCES]).stdout.strip()
        out = {}
        for v in ALLOWED:
            r = self.run(["docker", "image", "inspect", "--format",
                          "{{index .Config.Labels \"" + IMAGE_LABEL + "\"}}", f"testapp:{v}"], None)
            label = r.stdout.strip() if r.returncode == 0 else ""
            if r.returncode != 0:
                out[v] = {"commit": None, "fresh": False, "reason": "image not built"}
            elif not label or label == "<no value>":
                out[v] = {"commit": None, "fresh": False, "reason": "image has no commit label"}
            elif dirty:
                out[v] = {"commit": label, "fresh": False, "reason": "image sources have uncommitted changes"}
            else:
                d = git(["diff", "--quiet", label, "HEAD", "--", *IMAGE_SOURCES])
                reason = {0: None, 1: "image sources changed since the image's commit"}.get(
                    d.returncode, "image's commit is unknown to this repo")
                out[v] = {"commit": label, "fresh": reason is None, "reason": reason}
        return out

    def current_version(self) -> dict:
        r = self.run(["docker", "inspect", "-f", "{{.Config.Image}} {{.State.Status}}", CONTAINER], None)
        if r.returncode != 0:
            return {"version": None, "status": "absent"}
        image, status = (r.stdout.strip().split(" ", 1) + [""])[:2]
        version = image.split(":", 1)[1] if image.startswith("testapp:") else None
        return {"version": version, "status": status}

    def history_records(self) -> list[dict]:
        if not self.history.exists():
            return []
        out = []
        for line in self.history.read_text(encoding="utf-8").splitlines():
            try:
                out.append(json.loads(line))
            except ValueError:
                continue
        return out

    # ---- actions ------------------------------------------------------------
    def deploy(self, version: str, action: str = "deploy") -> dict:
        validate(version)
        fault = self._fault()
        before = self.current_version()
        img = self.run(["docker", "image", "inspect", "--format", "{{.Id}}", f"testapp:{version}"], None)
        if img.returncode != 0:
            return self._record(action, before, version, "failed", detail=f"image testapp:{version} not built")
        up = self.run(["docker", "compose", "-f", str(COMPOSE_FILE), "-p", PROJECT, "up", "-d"],
                      {"TESTAPP_VERSION": version, "TESTAPP_FAULT": fault})
        if up.returncode != 0:
            return self._record(action, before, version, "failed", detail=up.stderr.strip()[-300:])
        status = "unknown"
        for _ in range(20):
            cur = self.current_version()
            status = cur["status"]
            if status == "running" and cur["version"] == version:
                break
            self.sleep(1)
        else:
            return self._record(action, before, version, "failed", detail=f"container status {status}")
        self.sleep(2)
        probe = self.run(["docker", "exec", CONTAINER, "python", "-c", HEALTH_PROBE], None)
        health = int(probe.stdout.strip()) if probe.returncode == 0 and probe.stdout.strip().isdigit() else None
        return self._record(action, before, version, "started", health=health)

    def rollback(self) -> dict:
        cur = self.current_version()["version"]
        for rec in reversed(self.history_records()):
            if rec.get("result") == "started" and rec.get("to") in ALLOWED and rec.get("to") != cur:
                return self.deploy(rec["to"], action="rollback")
        if cur is not None and cur != ALLOWED[0]:
            # no earlier version recorded (fresh history): v1 is the known-good baseline
            return self.deploy(ALLOWED[0], action="rollback")
        raise DeployError("no earlier successful version in the deploy history")

    def _record(self, action: str, before: dict, to: str, result: str,
                health: int | None = None, detail: str | None = None) -> dict:
        rec = {
            "ts": datetime.now(KST).isoformat(timespec="seconds"),
            "action": action,
            "from": before.get("version"),
            "to": to,
            "result": result,
            "health_status": health,
        }
        if detail:
            rec["detail"] = detail
        self.history.parent.mkdir(mode=0o700, exist_ok=True)
        fd = os.open(self.history, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
        with os.fdopen(fd, "a", encoding="utf-8") as f:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")
        return rec
