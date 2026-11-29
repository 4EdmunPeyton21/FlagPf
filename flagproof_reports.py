"""Collect and export check results for terminal output, CI, JUnit XML, Markdown, and HTML."""
from __future__ import annotations

import json
import os
import xml.etree.ElementTree as ET
from collections import Counter
from html import escape
from pathlib import Path
from typing import Any


def record(
    rows: list[dict[str, Any]],
    persona: str,
    check: str,
    status: str,
    detail: str,
    attribution: str = "",
) -> None:
    """Append a structured check row and log a concise terminal summary line."""
    rows.append(
        {
            "persona": persona,
            "check": check,
            "status": status,
            "detail": detail,
            "attribution": attribution,
            "evidence": [],
        }
    )
    suffix = f"  [{attribution}]" if attribution else ""
    print(f"{status}  {persona}  {check}  {detail}{suffix}")


def _badge_class(status: str) -> str:
    return {
        "PASS": "ok",
        "SYNCED": "ok",
        "ROLLOUT LEAK": "leak",
        "DRIFT": "leak",
        "FAIL": "fail",
        "ERROR": "err",
    }.get(status, "err")


def _render_evidence_html(evidence: list[str]) -> str:
    parts = []
    for path in evidence:
        name = Path(path).name
        escaped_path = escape(path)
        escaped_name = escape(name)
        if path.lower().endswith(".png"):
            parts.append(
                f'<a class="thumb" href="{escaped_path}" title="{escaped_name}">'
                f'<img src="{escaped_path}" alt="{escaped_name}"></a>'
            )
        else:
            parts.append(f'<a class="pill-link" href="{escaped_path}">{escaped_name}</a>')
    return " ".join(parts)


def _render_coverage_html(coverage: dict[str, Any] | None) -> str:
    if not coverage:
        return ""
    covered = ", ".join(escape(f) for f in coverage.get("covered", [])) or "none"
    uncovered = ", ".join(escape(f) for f in coverage.get("uncovered", [])) or "none"
    pct = coverage.get("coverage_pct", 100.0)
    return (
        f'<section class="panel"><h2>Codebase Flag Coverage ({pct}%)</h2>'
        f"<p><strong>Covered:</strong> <code>{covered}</code></p>"
        f"<p><strong>Uncovered:</strong> <code>{uncovered}</code></p></section>"
    )


def _render_drift_html(drift_rows: list[dict[str, Any]] | None) -> str:
    if not drift_rows:
        return ""
    trs = []
    for row in drift_rows:
        badge = f'<span class="badge {_badge_class(row["status"])}">{escape(row["status"])}</span>'
        trs.append(
            f"<tr><td>{escape(row['persona'])}</td><td>{escape(row['check'])}</td>"
            f"<td>{badge}</td><td>{escape(row['detail'])}</td></tr>"
        )
    return (
        '<section class="panel"><h2>Environment Drift Matrix</h2>'
        "<table><thead><tr><th>Persona</th><th>Comparison</th><th>Status</th><th>Detail</th></tr></thead>"
        f"<tbody>{''.join(trs)}</tbody></table></section>"
    )


def _render_split_html(split_report: dict[str, Any] | None) -> str:
    if not split_report:
        return ""
    rows = []
    for variant, info in (split_report.get("distribution") or {}).items():
        rows.append(
            f"<tr><td><code>{escape(str(variant))}</code></td><td>{info['count']}</td>"
            f"<td>{info['pct']:.1f}%</td><td>{escape(str(info.get('expected', '–')))}</td></tr>"
        )
    det = "deterministic" if split_report.get("deterministic") else "NON-DETERMINISTIC"
    return (
        f'<section class="panel"><h2>Multivariate Split Audit: <code>{escape(split_report["flag"])}</code></h2>'
        f"<p>Samples: <strong>{split_report['samples']}</strong> · Sticky bucketing: <strong>{det}</strong> · "
        f"Status: <strong>{escape(split_report['status'])}</strong></p>"
        "<table><thead><tr><th>Variant</th><th>Count</th><th>Observed %</th><th>Expected %</th></tr></thead>"
        f"<tbody>{''.join(rows)}</tbody></table></section>"
    )


def render_markdown_summary(
    project: str,
    rows: list[dict[str, Any]],
    *,
    coverage: dict[str, Any] | None = None,
    drift_rows: list[dict[str, Any]] | None = None,
) -> str:
    """Build a GitHub-flavored Markdown rollout summary suitable for PRs and Job Summaries."""
    counts = Counter(row["status"] for row in rows)
    lines = [
        f"## FlagProof Rollout Report — `{project}`",
        "",
        f"**{counts['PASS']} passed** · **{counts['ROLLOUT LEAK']} rollout leaks** · **{counts['FAIL']} failed** · **{counts['ERROR']} errors**",
    ]
    if coverage:
        lines.append(
            f"**Flag Coverage:** {coverage['tested_count']}/{coverage['total_count']} "
            f"({coverage['coverage_pct']}%) · Uncovered: {', '.join(coverage['uncovered']) or 'none'}"
        )
    lines.extend(["", "| Persona | Check | Result | Detail | Root Cause |", "|---|---|---|---|---|"])
    for row in rows:
        lines.append(
            f"| {row['persona']} | `{row['check']}` | **{row['status']}** | {row['detail']} | {row.get('attribution') or '–'} |"
        )
    if drift_rows:
        drifted = sum(1 for d in drift_rows if d["status"] == "DRIFT")
        lines.extend(["", f"### Environment Drift ({drifted} drifted)", "", "| Persona | Check | Status | Detail |", "|---|---|---|---|"])
        for d in drift_rows:
            lines.append(f"| {d['persona']} | `{d['check']}` | **{d['status']}** | {d['detail']} |")
    return "\n".join(lines) + "\n"


def write_reports(
    folder: Path,
    project: str,
    rows: list[dict[str, Any]],
    *,
    coverage: dict[str, Any] | None = None,
    drift_rows: list[dict[str, Any]] | None = None,
    split_report: dict[str, Any] | None = None,
) -> None:
    """Write JSON, JUnit XML, Markdown, and interactive HTML proof reports into folder."""
    counts = Counter(row["status"] for row in rows)
    failures = counts["FAIL"] + counts["ROLLOUT LEAK"]
    summary = f"{counts['PASS']} passed, {failures} failed, {counts['ERROR']} errors"

    payload: dict[str, Any] = {
        "project": project,
        "summary": {
            "passed": counts["PASS"],
            "leaks": counts["ROLLOUT LEAK"],
            "failed": failures,
            "errors": counts["ERROR"],
        },
        "checks": rows,
    }
    if coverage is not None:
        payload["coverage"] = coverage
    if drift_rows is not None:
        payload["drift"] = drift_rows
    if split_report is not None:
        payload["split_audit"] = split_report

    (folder / "results.json").write_text(json.dumps(payload, indent=2), encoding="utf-8")

    suite = ET.Element(
        "testsuite",
        name=project,
        tests=str(len(rows)),
        failures=str(failures),
        errors=str(counts["ERROR"]),
    )
    body = []
    for row in rows:
        case = ET.SubElement(suite, "testcase", classname=row["persona"], name=row["check"])
        status = row["status"]
        if status != "PASS":
            msg = f"{row['detail']} ({row['attribution']})" if row.get("attribution") else row["detail"]
            ET.SubElement(case, "error" if status == "ERROR" else "failure", message=msg).text = status
        if row["evidence"]:
            ET.SubElement(case, "system-out").text = "\n".join(row["evidence"])
        badge = f'<span class="badge {_badge_class(status)}">{escape(status)}</span>'
        attr = escape(row.get("attribution") or "–")
        links = _render_evidence_html(row["evidence"])
        body.append(
            f"<tr><td>{escape(row['persona'])}</td><td><code>{escape(row['check'])}</code></td>"
            f"<td>{badge}</td><td>{escape(row['detail'])}</td><td>{attr}</td><td>{links}</td></tr>"
        )
    ET.ElementTree(suite).write(folder / "junit.xml", encoding="utf-8", xml_declaration=True)

    markdown = render_markdown_summary(project, rows, coverage=coverage, drift_rows=drift_rows)
    (folder / "summary.md").write_text(markdown, encoding="utf-8")
    step_summary = os.getenv("GITHUB_STEP_SUMMARY")
    if step_summary:
        try:
            with open(step_summary, "a", encoding="utf-8") as fh:
                fh.write(markdown)
        except OSError:
            pass

    cov_kpi = f'<div class="kpi"><span>Coverage</span><strong>{coverage["coverage_pct"]}%</strong></div>' if coverage else ""
    html = f"""<!doctype html><html lang="en"><meta charset="utf-8"><title>FlagProof · {escape(project)}</title>
<style>
:root{{--bg:#f6f5f0;--card:#fffdf8;--ink:#1b2e26;--muted:#5b6d64;--line:#d5ddd5;--ok:#157347;--leak:#b45309;--fail:#b91c1c;--err:#6d28d9}}
*{{box-sizing:border-box}}body{{margin:0;padding:32px 4vw;background:var(--bg);color:var(--ink);font:15px/1.5 system-ui,-apple-system,sans-serif}}
h1{{margin:0 0 6px;font-size:28px}}.sub{{color:var(--muted);margin:0 0 22px}}
.kpis{{display:flex;flex-wrap:wrap;gap:12px;margin:0 0 24px}}
.kpi{{background:var(--card);border:1px solid var(--line);border-radius:10px;padding:12px 18px;min-width:130px}}
.kpi span{{display:block;font-size:12px;text-transform:uppercase;letter-spacing:.05em;color:var(--muted)}}
.kpi strong{{font-size:24px}}
.panel{{background:var(--card);border:1px solid var(--line);border-radius:12px;padding:18px 20px;margin:0 0 20px;overflow-x:auto}}
table{{width:100%;border-collapse:collapse}}th,td{{padding:10px 8px;border-bottom:1px solid var(--line);text-align:left;vertical-align:top}}
th{{font-size:12px;text-transform:uppercase;letter-spacing:.04em;color:var(--muted)}}
.badge{{display:inline-block;padding:2px 8px;border-radius:999px;font-size:12px;font-weight:700;color:#fff}}
.ok{{background:var(--ok)}}.leak{{background:var(--leak)}}.fail{{background:var(--fail)}}.err{{background:var(--err)}}
.thumb img{{width:110px;border:1px solid var(--line);border-radius:6px;display:block;margin-bottom:4px}}
.pill-link{{display:inline-block;font-size:12px;padding:2px 8px;border:1px solid var(--line);border-radius:6px;color:var(--ink);text-decoration:none}}
code{{background:#eef2ec;padding:1px 5px;border-radius:4px;font-size:13px}}
</style>
<h1>{escape(project)} · FlagProof Report</h1><p class="sub">{escape(summary)}</p>
<div class="kpis">
  <div class="kpi"><span>Passed</span><strong>{counts['PASS']}</strong></div>
  <div class="kpi"><span>Rollout Leaks</span><strong>{counts['ROLLOUT LEAK']}</strong></div>
  <div class="kpi"><span>Failed</span><strong>{counts['FAIL']}</strong></div>
  <div class="kpi"><span>Errors</span><strong>{counts['ERROR']}</strong></div>
  {cov_kpi}
</div>
<section class="panel"><table><thead><tr><th>Persona</th><th>Check</th><th>Result</th><th>Details</th><th>Root Cause</th><th>Evidence</th></tr></thead>
<tbody>{''.join(body)}</tbody></table></section>
{_render_drift_html(drift_rows)}{_render_coverage_html(coverage)}{_render_split_html(split_report)}
</html>"""
    (folder / "index.html").write_text(html, encoding="utf-8")
    print(f"{summary}. Report: {folder / 'index.html'}")
