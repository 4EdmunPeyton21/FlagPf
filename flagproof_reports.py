"""Collect and export check results for terminal output, CI, JUnit XML, Markdown, and HTML."""
from __future__ import annotations

import json
import os
import sys
import xml.etree.ElementTree as ET
from collections import Counter
from html import escape
from pathlib import Path
from typing import Any


_ANSI = {
    "PASS": "\033[92m",
    "SYNCED": "\033[92m",
    "ROLLOUT LEAK": "\033[93m",
    "DRIFT": "\033[93m",
    "FAIL": "\033[91m",
    "ERROR": "\033[95m",
}
_RESET = "\033[0m"
_PALETTE = ["#157347", "#6d28d9", "#0f766e", "#b45309", "#1d4ed8"]


def colorize(status: str) -> str:
    """Wrap status badge in ANSI color when writing to an interactive TTY without NO_COLOR."""
    if sys.stdout.isatty() and not os.getenv("NO_COLOR"):
        code = _ANSI.get(status)
        if code:
            return f"{code}{status}{_RESET}"
    return status


def record(
    rows: list[dict[str, Any]],
    persona: str,
    check: str,
    status: str,
    detail: str,
    attribution: str = "",
) -> None:
    """Append a structured check row and log a color-aware terminal summary line."""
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
    print(f"{colorize(status)}  {persona}  {check}  {detail}{suffix}")


def _badge_class(status: str) -> str:
    return {
        "PASS": "ok",
        "SYNCED": "ok",
        "ROLLOUT LEAK": "leak",
        "DRIFT": "leak",
        "FAIL": "fail",
        "ERROR": "err",
    }.get(status, "err")


def _render_evidence_html(evidence: list[str], folder: Path) -> str:
    parts = []
    for path in evidence:
        name = Path(path).name
        escaped_path = escape(path)
        escaped_name = escape(name)
        if path.lower().endswith(".png"):
            parts.append(
                f'<button type="button" class="thumb-btn" onclick="openLightbox(\'{escaped_path}\', \'{escaped_name}\')">'
                f'<img src="{escaped_path}" alt="{escaped_name}"></button>'
            )
        else:
            cmd = escape(f"python -m playwright show-trace {folder / path}")
            parts.append(
                f'<a class="pill-link" href="{escaped_path}">{escaped_name}</a> '
                f'<button type="button" class="copy-btn" data-cmd="{cmd}" onclick="copyCmd(this)">Copy trace cmd</button>'
            )
    return " ".join(parts)


def _render_gallery_html(previews: list[dict[str, str]] | None) -> str:
    if not previews:
        return ""
    cards = []
    for item in previews:
        img = escape(item["image"])
        persona = escape(item["persona"])
        mode = escape(item.get("mode", "browser"))
        status = item["status"]
        badge = f'<span class="badge {_badge_class(status)}">{escape(status)}</span>'
        cards.append(
            f'<div class="gallery-card"><div class="gallery-head"><strong>{persona}</strong>'
            f'<span><span class="mode-tag">{mode}</span> {badge}</span></div>'
            f'<button type="button" class="gallery-img-btn" onclick="openLightbox(\'{img}\', \'{persona} ({mode})\')">'
            f'<img src="{img}" alt="{persona} {mode}"></button></div>'
        )
    return f'<section class="panel"><h2>Visual Persona Gallery</h2><div class="gallery">{"".join(cards)}</div></section>'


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
    dist = split_report.get("distribution") or {}
    bars = []
    rows = []
    for idx, (variant, info) in enumerate(dist.items()):
        color = _PALETTE[idx % len(_PALETTE)]
        pct = float(info["pct"])
        bars.append(
            f'<div class="split-seg" style="width:{pct:.1f}%;background:{color}" '
            f'title="{escape(str(variant))}: {pct:.1f}%">{escape(str(variant))} ({pct:.1f}%)</div>'
        )
        rows.append(
            f"<tr><td><span class=\"dot\" style=\"background:{color}\"></span><code>{escape(str(variant))}</code></td>"
            f"<td>{info['count']}</td><td>{pct:.1f}%</td><td>{escape(str(info.get('expected', '–')))}</td></tr>"
        )
    det = "deterministic" if split_report.get("deterministic") else "NON-DETERMINISTIC"
    return (
        f'<section class="panel"><h2>Multivariate Split Audit: <code>{escape(split_report["flag"])}</code></h2>'
        f"<p>Samples: <strong>{split_report['samples']}</strong> · Sticky bucketing: <strong>{det}</strong> · "
        f"Status: <strong>{escape(split_report['status'])}</strong></p>"
        f'<div class="split-bar">{"".join(bars)}</div>'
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
    previews: list[dict[str, str]] | None = None,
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
    if previews is not None:
        payload["previews"] = previews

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
        links = _render_evidence_html(row["evidence"], folder)
        category = "chaos" if str(row["check"]).startswith("chaos:") else ("fail" if status != "PASS" else "pass")
        body.append(
            f'<tr data-status="{escape(status)}" data-cat="{category}"><td>{escape(row["persona"])}</td>'
            f'<td><code>{escape(row["check"])}</code></td><td>{badge}</td><td>{escape(row["detail"])}</td>'
            f"<td>{attr}</td><td>{links}</td></tr>"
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
:root{{--bg:#f6f5f0;--card:#fffdf8;--ink:#1b2e26;--muted:#5b6d64;--line:#d5ddd5;--code:#eef2ec;--ok:#157347;--leak:#b45309;--fail:#b91c1c;--err:#6d28d9}}
body.dark{{--bg:#0f1714;--card:#17221e;--ink:#ebf2ee;--muted:#99aea3;--line:#2b3b34;--code:#22312b}}
*{{box-sizing:border-box}}body{{margin:0;padding:28px 4vw;background:var(--bg);color:var(--ink);font:15px/1.5 system-ui,-apple-system,sans-serif;transition:background .15s}}
.topbar{{display:flex;justify-content:space-between;align-items:flex-start;gap:12px;flex-wrap:wrap;margin-bottom:18px}}
h1{{margin:0 0 4px;font-size:28px}}.sub{{color:var(--muted);margin:0}}
.theme-btn,.filter-btn,.copy-btn{{background:var(--card);color:var(--ink);border:1px solid var(--line);border-radius:8px;padding:6px 12px;font:inherit;font-size:13px;cursor:pointer}}
.filter-btn.active{{background:var(--ink);color:var(--bg);border-color:var(--ink)}}
.kpis{{display:flex;flex-wrap:wrap;gap:12px;margin:0 0 22px}}
.kpi{{background:var(--card);border:1px solid var(--line);border-radius:10px;padding:12px 18px;min-width:130px}}
.kpi span{{display:block;font-size:12px;text-transform:uppercase;letter-spacing:.05em;color:var(--muted)}}.kpi strong{{font-size:24px}}
.panel{{background:var(--card);border:1px solid var(--line);border-radius:12px;padding:18px 20px;margin:0 0 20px;overflow-x:auto}}
.toolbar{{display:flex;gap:8px;flex-wrap:wrap;align-items:center;margin-bottom:14px}}
.search{{margin-left:auto;padding:6px 12px;border:1px solid var(--line);border-radius:8px;background:var(--bg);color:var(--ink);font:inherit;font-size:13px;min-width:210px}}
table{{width:100%;border-collapse:collapse}}th,td{{padding:10px 8px;border-bottom:1px solid var(--line);text-align:left;vertical-align:top}}
th{{font-size:12px;text-transform:uppercase;letter-spacing:.04em;color:var(--muted)}}
.badge{{display:inline-block;padding:2px 8px;border-radius:999px;font-size:12px;font-weight:700;color:#fff}}
.ok{{background:var(--ok)}}.leak{{background:var(--leak)}}.fail{{background:var(--fail)}}.err{{background:var(--err)}}
.thumb-btn,.gallery-img-btn{{border:0;padding:0;background:none;cursor:pointer}}
.thumb-btn img{{width:110px;border:1px solid var(--line);border-radius:6px;display:block;margin-bottom:4px}}
.gallery{{display:grid;grid-template-columns:repeat(auto-fit,minmax(240px,1fr));gap:14px}}
.gallery-card{{border:1px solid var(--line);border-radius:10px;padding:10px;background:var(--bg)}}
.gallery-head{{display:flex;justify-content:space-between;align-items:center;gap:8px;margin-bottom:8px;font-size:13px}}
.mode-tag{{font-size:11px;padding:1px 6px;border-radius:6px;border:1px solid var(--line);color:var(--muted)}}
.gallery-img-btn img{{width:100%;border-radius:6px;border:1px solid var(--line);display:block}}
.pill-link{{display:inline-block;font-size:12px;padding:3px 8px;border:1px solid var(--line);border-radius:6px;color:var(--ink);text-decoration:none}}
.copy-btn{{padding:3px 8px;font-size:12px}}
code{{background:var(--code);padding:1px 5px;border-radius:4px;font-size:13px}}
.split-bar{{display:flex;height:28px;border-radius:999px;overflow:hidden;border:1px solid var(--line);margin:12px 0 16px}}
.split-seg{{color:#fff;font-size:12px;font-weight:600;display:flex;align-items:center;justify-content:center;white-space:nowrap;padding:0 8px}}
.dot{{display:inline-block;width:10px;height:10px;border-radius:50%;margin-right:6px}}
.lightbox{{position:fixed;inset:0;background:rgba(0,0,0,.78);display:none;align-items:center;justify-content:center;padding:24px;z-index:50}}
.lightbox.open{{display:flex}}.lightbox-box{{background:var(--card);border-radius:12px;padding:14px;max-width:960px;width:100%}}
.lightbox-box img{{width:100%;border-radius:8px;display:block;max-height:80vh;object-fit:contain}}
.lightbox-head{{display:flex;justify-content:space-between;align-items:center;margin-bottom:10px}}
</style>
<div class="topbar"><div><h1>{escape(project)} · FlagProof Report</h1><p class="sub">{escape(summary)}</p></div>
<button type="button" class="theme-btn" onclick="document.body.classList.toggle('dark')">Toggle theme</button></div>
<div class="kpis">
  <div class="kpi"><span>Passed</span><strong>{counts['PASS']}</strong></div>
  <div class="kpi"><span>Rollout Leaks</span><strong>{counts['ROLLOUT LEAK']}</strong></div>
  <div class="kpi"><span>Failed</span><strong>{counts['FAIL']}</strong></div>
  <div class="kpi"><span>Errors</span><strong>{counts['ERROR']}</strong></div>
  {cov_kpi}
</div>
{_render_gallery_html(previews)}
<section class="panel">
  <div class="toolbar">
    <button type="button" class="filter-btn active" onclick="filterRows('all', this)">All</button>
    <button type="button" class="filter-btn" onclick="filterRows('fail', this)">Leaks &amp; Fails</button>
    <button type="button" class="filter-btn" onclick="filterRows('pass', this)">Passed</button>
    <button type="button" class="filter-btn" onclick="filterRows('chaos', this)">Chaos</button>
    <input class="search" type="search" placeholder="Filter by persona, flag, or rule…" oninput="searchRows(this.value)">
  </div>
  <table id="checks-table"><thead><tr><th>Persona</th><th>Check</th><th>Result</th><th>Details</th><th>Root Cause</th><th>Evidence</th></tr></thead>
  <tbody>{''.join(body)}</tbody></table>
</section>
{_render_drift_html(drift_rows)}{_render_coverage_html(coverage)}{_render_split_html(split_report)}
<div id="lightbox" class="lightbox" onclick="if(event.target===this)this.classList.remove('open')">
  <div class="lightbox-box"><div class="lightbox-head"><strong id="lb-title"></strong>
  <button type="button" class="theme-btn" onclick="document.getElementById('lightbox').classList.remove('open')">Close</button></div>
  <img id="lb-img" alt="Preview"></div>
</div>
<script>
let currentFilter='all', currentQuery='';
function applyFilters(){{
  document.querySelectorAll('#checks-table tbody tr').forEach((tr)=>{{
    const st=tr.dataset.status, cat=tr.dataset.cat, txt=tr.textContent.toLowerCase();
    const okFilter=currentFilter==='all'||(currentFilter==='fail'&&st!=='PASS')||(currentFilter==='pass'&&st==='PASS')||(currentFilter==='chaos'&&cat==='chaos');
    tr.style.display=(okFilter&&(!currentQuery||txt.includes(currentQuery)))?'':'none';
  }});
}}
function filterRows(mode, btn){{
  currentFilter=mode;
  document.querySelectorAll('.filter-btn').forEach((b)=>b.classList.remove('active'));
  btn.classList.add('active'); applyFilters();
}}
function searchRows(q){{ currentQuery=q.trim().toLowerCase(); applyFilters(); }}
function openLightbox(src, title){{
  document.getElementById('lb-img').src=src;
  document.getElementById('lb-title').textContent=title;
  document.getElementById('lightbox').classList.add('open');
}}
function copyCmd(btn){{
  navigator.clipboard?.writeText(btn.dataset.cmd);
  const prev=btn.textContent; btn.textContent='Copied!'; setTimeout(()=>btn.textContent=prev,1200);
}}
document.addEventListener('keydown',(e)=>{{if(e.key==='Escape')document.getElementById('lightbox').classList.remove('open');}});
</script>
</html>"""
    (folder / "index.html").write_text(html, encoding="utf-8")
    print(f"{summary}. Report: {folder / 'index.html'}")
