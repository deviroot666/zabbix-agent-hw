"""Isolated test runs and candidate image builds for the fix stage (SPEC 17, layer 3).

Only code here builds docker commands; no part of them comes from an agent. The source mounted
into the sandbox is the fix workspace copy (var/fix/<run>/patched); tests are mounted read-only
from the repository, never from the copy, and their hashes are checked before every run.

Test container: no network, read-only root, tmpfs /tmp (noexec), 128 MB memory and no swap,
64 processes, half a CPU, non-root user, all capabilities dropped, no-new-privileges,
no docker socket, no environment from the host, 60 s timeout inside and 90 s outside.
"""
from __future__ import annotations

import hashlib
import os
import re
import subprocess
from pathlib import Path
from typing import Callable

REPO_ROOT = Path(__file__).resolve().parents[2]
TESTAPP = REPO_ROOT / "testapp"
HIDDEN_TESTS = TESTAPP / "hidden_tests"   # run during the scenario; result shown to agents
STRICT_TESTS = TESTAPP / "strict_tests"   # run by the orchestrator after the scenario only
TEST_IMAGE = "testapp-test:latest"
PROTECTED = ("testapp/Dockerfile", "testapp/Dockerfile.test", "testapp/compose.yaml")
PROTECTED_DIRS = ("testapp/hidden_tests", "testapp/strict_tests")
RUN_TIMEOUT_S = 90

Runner = Callable[[list[str], float], subprocess.CompletedProcess]


class SandboxError(RuntimeError):
    pass


def _default_runner(cmd: list[str], timeout: float) -> subprocess.CompletedProcess:
    # docker CLI gets only PATH and HOME: no secrets from the agent runner's environment
    env = {"PATH": "/usr/local/bin:/usr/bin:/bin", "HOME": os.environ.get("HOME", "/tmp")}
    return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, check=False, env=env)


def protected_hashes(root: Path = REPO_ROOT) -> dict[str, str]:
    """sha256 of the files an agent must never be able to change (tests, Dockerfiles, compose)."""
    files = [root / p for p in PROTECTED]
    for d in PROTECTED_DIRS:
        files += sorted(p for p in (root / d).rglob("*") if p.is_file() and "__pycache__" not in p.parts)
    out = {}
    for f in files:
        if f.exists():
            out[f.relative_to(root).as_posix()] = hashlib.sha256(f.read_bytes()).hexdigest()
    return out


def verify_protected(expected: dict[str, str], root: Path = REPO_ROOT) -> None:
    now = protected_hashes(root)
    if now != expected:
        changed = sorted(k for k in set(now) | set(expected) if now.get(k) != expected.get(k))
        raise SandboxError(f"protected files changed since the scenario started: {', '.join(changed)}")


def test_argv(src_dir: Path, tests_dir: Path, version: str, image: str = TEST_IMAGE) -> list[str]:
    if not re.fullmatch(r"v[0-9]+", version):
        raise SandboxError("bad version")
    return [
        "docker", "run", "--rm",
        "--network", "none",
        "--read-only", "--tmpfs", "/tmp:rw,size=16m,noexec,nosuid,nodev",
        "--memory", "128m", "--memory-swap", "128m",
        "--pids-limit", "64", "--cpus", "0.5",
        "--user", "10001:10001", "--cap-drop", "ALL", "--security-opt", "no-new-privileges",
        "-e", f"APP_VERSION={version}", "-e", "SRC_DIR=/src", "-e", "PYTHONDONTWRITEBYTECODE=1",
        "-v", f"{src_dir}:/src:ro", "-v", f"{tests_dir}:/tests:ro",
        image,
        "timeout", "60", "python", "-m", "pytest", "-q", "-p", "no:cacheprovider", "-rf", "/tests",
    ]


_SUMMARY = re.compile(r"(\d+) (passed|failed|error|errors|skipped)")


def parse_pytest(out: str) -> dict:
    counts = {"passed": 0, "failed": 0, "error": 0, "skipped": 0}
    for n, what in _SUMMARY.findall(out.splitlines()[-1] if out.strip() else ""):
        counts["error" if what.startswith("error") else what] += int(n)
    failed = [m.split("::")[-1].split(" ")[0] for m in re.findall(r"^FAILED (\S+)", out, re.M)]
    return {**counts, "failed_names": failed}


def run_tests(src_dir: Path, tests_dir: Path, version: str, expected_hashes: dict[str, str],
              runner: Runner = _default_runner) -> dict:
    verify_protected(expected_hashes)
    try:
        r = runner(test_argv(src_dir, tests_dir, version), RUN_TIMEOUT_S)
    except subprocess.TimeoutExpired:
        return {"passed": 0, "failed": 0, "error": 1, "skipped": 0, "failed_names": [], "ok": False,
                "note": f"timeout after {RUN_TIMEOUT_S}s"}
    res = parse_pytest(r.stdout)
    res["ok"] = r.returncode == 0 and res["failed"] == 0 and res["error"] == 0 and res["passed"] > 0
    res["output_tail"] = (r.stdout + r.stderr)[-2000:]
    return res


def build_argv(context: Path, tag: str, commit: str) -> list[str]:
    """Candidate image from the patched copy, with the repository's Dockerfile and no network."""
    if not re.fullmatch(r"v[34]-fix-[0-9a-f]{6}", tag):
        raise SandboxError("bad candidate tag")
    return ["docker", "build", "-q", "--network=none", "-f", str(TESTAPP / "Dockerfile"),
            "--build-arg", f"VERSION={tag}", "--label", f"testapp.commit={commit}",
            "--label", "testapp.candidate=1", "-t", f"testapp:{tag}", str(context)]
