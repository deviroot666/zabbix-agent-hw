#!/usr/bin/env python3
"""Export one finished run as a single self-contained HTML file (SPEC 16).

  python dashboard/dash_export.py <run_id> [-o OUT.html] [--data-root VAR_DIR]

Default output: var/exports/<run_id>.html (gitignored). The page has no script and loads nothing:
one inline <style> allowed by its sha256 hash in a CSP meta tag; no external URL, image or font.
Every text goes through masking (dash_data) and html.escape, so nothing an agent wrote is
interpreted as HTML. Phase 1 content: run summary, board records, the chief's verdict.
"""
from __future__ import annotations

import argparse
import base64
import hashlib
import html
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import dash_data  # noqa: E402

REPO_ROOT = dash_data.REPO_ROOT
KST = timezone(timedelta(hours=9))

STYLE = """
body{font-family:system-ui,-apple-system,"Segoe UI","Malgun Gothic","Apple SD Gothic Neo",sans-serif;
margin:24px;color:#1d1d1f;background:#fff;line-height:1.5}
h1{font-size:20px;margin:0 0 8px}h2{font-size:16px;margin:28px 0 8px;border-bottom:1px solid #ddd;padding-bottom:4px}
table{border-collapse:collapse;width:100%;font-size:13px}th,td{border:1px solid #ddd;padding:4px 6px;
vertical-align:top;text-align:left}th{background:#f4f4f6}.pre{white-space:pre-wrap;word-break:break-word}
ul.meta{padding-left:18px;margin:4px 0}ul.ev{margin:0;padding-left:16px}
.b{display:inline-block;padding:0 6px;border-radius:8px;font-weight:600;font-size:12px;background:#eee}
.ok{background:#d9f2df;color:#0b6b2b}.bad{background:#fbdcdc;color:#9b1111}.warn{background:#fdf0cc;color:#7a5600}
.info{background:#dde9fb;color:#16437e}.note{color:#666;font-size:12px}
.banner{padding:6px 10px;border-radius:6px;background:#fdf0cc;color:#7a5600;font-weight:600}
""".strip()

GOOD = {"PASS", "completed", "승인", "done"}
BAD = {"FAIL", "failed", "반려", "error"}
WARN = {"WARN", "skipped", "수정 안 함", "aborted"}
INFO = {"started", "rolled_back", "제출"}


def result_class(value) -> str:
    """A fixed class name; the value itself never becomes markup."""
    v = str(value or "")
    return "ok" if v in GOOD else "bad" if v in BAD else "warn" if v in WARN else "info" if v in INFO else ""


def esc(value) -> str:
    return html.escape("" if value is None else str(value), quote=True)


def badge(value) -> str:
    if value in (None, ""):
        return ""
    return f'<span class="b {result_class(value)}">{esc(value)}</span>'


class NotFinished(RuntimeError):
    pass


def render_run_html(data: dash_data.DataSource, run_id: str, generated_at: str | None = None) -> str:
    b = data.board(run_id)  # validates the run id, raises NotFound
    if b["active"]:
        raise NotFinished(f"run {run_id} is still in progress")
    s = data.run_summary(run_id)
    gen = generated_at or datetime.now(KST).isoformat(timespec="seconds")
    p = []
    p.append(f"<h1>시나리오 실행 {esc(run_id)}</h1>")
    if s.get("dry_run"):
        p.append('<p class="banner">모의 실행 (LLM 호출 없음): 대본대로 움직이는 Agent가 쓴 기록이다. '
                 '판정은 실제 평가가 아니다.</p>')
    p.append('<ul class="meta">')
    p.append(f"<li>시나리오: {esc(s['scenario'] or '-')}</li>")
    p.append(f"<li>첫 기록 {esc(s['started'])} / 마지막 기록 {esc(s['last'])} / board 기록 {s['records']}건</li>")
    p.append(f"<li>상태: {esc(s['status'])} / 총괄 종합 판정: {badge(s['verdict']) or '없음'} / "
             f"롤백: {'함' if s['rolled_back'] else '안 함'}</li>")
    p.append("</ul>")

    p.append("<h2>board 기록 (시간순)</h2>")
    p.append("<table><thead><tr><th>id</th><th>시각</th><th>작성자</th><th>종류</th><th>결과</th>"
             "<th>내용</th><th>근거</th></tr></thead><tbody>")
    for e in b["events"]:
        evid = "".join(f"<li>{esc(x)}</li>" for x in e["evidence"])
        if e.get("evidence_cut"):
            evid += "<li>…(이하 생략)</li>"
        ev_html = '<ul class="ev">' + evid + "</ul>" if evid else ""
        p.append(f"<tr><td>{e['id']}</td><td>{esc(e['ts'][11:19] or e['ts'])}</td><td>{esc(e.get('author_label') or e['author'])}</td>"
                 f"<td>{esc(e['kind'])}</td><td>{badge(e['result'])}</td><td class=\"pre\">{esc(e['content'])}</td>"
                 f"<td>{ev_html}</td></tr>")
    p.append("</tbody></table>")

    v = b["verdict"]
    p.append("<h2>총괄 평가</h2>")
    if v:
        p.append(f"<p>종합 {badge(v['result'])}</p><p class=\"pre\">{esc(v['content'])}</p>")
        p.append("<table><thead><tr><th>항목</th><th>판정</th><th>이유</th></tr></thead><tbody>")
        for c in v.get("criteria", []):
            p.append(f"<tr><td>{esc(c['label'])}</td><td>{badge(c['verdict'])}</td>"
                     f"<td class=\"pre\">{esc(c['reason'])}</td></tr>")
        p.append("</tbody></table>")
    else:
        p.append("<p>평가 기록이 없다.</p>")

    p.append(f"<p class=\"note\">생성 {esc(gen)}. 모든 글은 마스킹을 거쳐 글자로만 표시했다. "
             "이 파일은 외부 자원을 불러오지 않는다.</p>")

    digest = base64.b64encode(hashlib.sha256(STYLE.encode("utf-8")).digest()).decode("ascii")
    csp = (f"default-src 'none'; style-src 'sha256-{digest}'; img-src 'none'; font-src 'none'; "
           "script-src 'none'; connect-src 'none'; base-uri 'none'; form-action 'none'")
    return ("<!DOCTYPE html>\n<html lang=\"ko\"><head><meta charset=\"utf-8\">"
            f"<meta http-equiv=\"Content-Security-Policy\" content=\"{csp}\">"
            "<meta name=\"referrer\" content=\"no-referrer\">"
            f"<title>시나리오 실행 {esc(run_id)}</title><style>{STYLE}</style></head><body>\n"
            + "\n".join(p) + "\n</body></html>\n")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Export one finished run as a self-contained HTML file")
    ap.add_argument("run_id")
    ap.add_argument("-o", "--output", type=Path, default=None)
    ap.add_argument("--data-root", type=Path, default=REPO_ROOT / "var", help="var/ directory to read")
    args = ap.parse_args(argv)
    data = dash_data.DataSource(args.data_root)
    try:
        page = render_run_html(data, args.run_id)
    except (dash_data.DataError, dash_data.NotFound, NotFinished) as e:
        print(f"export failed: {e}", file=sys.stderr)
        return 1
    out = args.output or (REPO_ROOT / "var" / "exports" / f"{args.run_id}.html")
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(page, encoding="utf-8")
    print(out)
    return 0


if __name__ == "__main__":
    sys.exit(main())
