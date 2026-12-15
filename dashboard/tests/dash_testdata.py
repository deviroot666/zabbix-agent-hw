"""Test data for the dashboard tests (imported by conftest and the tests)."""
import json
from pathlib import Path

HERE = Path(__file__).resolve().parent

# Real run: converted with dashboard/md_to_fixture.py from docs/runs/20261215-120443-wrong-diagnosis-0071.md
REAL_VAR = HERE / "fixtures" / "real"
REAL_RUN = "20261215-120443-wrong-diagnosis-0071"
REAL_MD = HERE.parents[1] / "docs" / "runs" / f"{REAL_RUN}.md"

# Synthetic data below is made up for tests only. The "secrets" are fake on purpose.
FAKE_TOKEN = "zbx-fake-token-0123456789abcdef"
FINISHED = "20261215-100000-config-aaaa"
ACTIVE = "20261215-110000-autofix-bbbb"
MALICIOUS = "20261215-090000-batch-cccc"


def write_jsonl(path: Path, rows) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        for r in rows:
            f.write((r if isinstance(r, str) else json.dumps(r, ensure_ascii=False)) + "\n")


def ev(i, author, kind, content, result=None, evidence=(), **extra):
    return {"id": i, "ts": f"2026-12-15T10:00:{i:02d}+09:00", "author": author, "kind": kind,
            "content": content, "evidence": list(evidence), "result": result, **extra}


CRIT5 = {k: {"verdict": "PASS", "reason": f"{k} ok"} for k in
         ("accuracy", "consistency", "evidence", "completeness", "speed")}


def build_var(tmp_path: Path) -> Path:
    v = tmp_path / "var"
    write_jsonl(v / "board" / f"{FINISHED}.jsonl", [
        ev(1, "deploy", "배포", "v1 → v2 배포 시작", "started", ["to=v2"]),
        ev(2, "zabbix", "관찰", "health 503", "FAIL", ["12:08 503"]),
        "{broken json line",
        ev(3, "dev", "진단", "설정 결함: ORDERS_BACKEND_URL 누락"),
        ev(4, "orchestrator", "결정", "롤백 지시"),
        ev(5, "deploy", "배포", "롤백 완료", "rolled_back"),
        ev(6, "chief", "평가", "전체 PASS", "PASS", criteria=CRIT5),
    ])
    # automatic-fix stage kinds (no verdict yet = in progress while the file is fresh)
    write_jsonl(v / "board" / f"{ACTIVE}.jsonl", [
        ev(1, "dev", "수정안", "batch.py qty → quantity", "제출"),
        ev(2, "orchestrator", "테스트", "pytest 12 passed", "PASS"),
        ev(3, "review", "검토", "범위 안의 수정", "승인"),
        ev(4, "zabbix", "후보 관찰", "후보 3분 관찰 문제 없음", "PASS"),
        ev(5, "deploy", "교체", "후보로 교체", "completed"),
        ev(6, "someone", "새 종류", "알 수 없는 종류", "MAYBE"),
    ])
    write_jsonl(v / "board" / f"{MALICIOUS}.jsonl", [
        ev(1, "dev", "진단", f"<script>alert(1)</script> token={FAKE_TOKEN} from 8.8.8.8",
           None, ["<img src=x onerror=alert(2)>", "Authorization: Bearer abcdefghijklmnop",
                  "sk-ant-api03-SECRETSECRET"]),
        ev(2, "chief", "평가", "<b>bold</b>", "FAIL", criteria={
            **CRIT5,
            "accuracy": {"verdict": "FAIL", "reason": "<script>x</script> password=hunter2"},
            "custom_x": {"verdict": "PASS", "reason": "unknown criterion"},
            "fix_safety": {"verdict": "WARN", "reason": "수정 범위 확인 필요"}}),
    ])
    return v


def fixed_now(var: Path, run_id: str, age_s: float):
    """A clock that makes the board file of run_id exactly age_s seconds old."""
    mtime = (var / "board" / f"{run_id}.jsonl").stat().st_mtime
    return lambda: mtime + age_s


def snapshot(root: Path) -> dict:
    """Every file and directory under root with size and mtime (to prove nothing was written)."""
    return {str(p.relative_to(root)): (p.is_dir(), 0 if p.is_dir() else p.stat().st_size, p.stat().st_mtime_ns)
            for p in sorted(root.rglob("*"))}
