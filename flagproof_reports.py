"""Collect and export the same check results for the terminal, CI, and reviewers."""
import json
import xml.etree.ElementTree as ET
from collections import Counter
from html import escape
from pathlib import Path


def record(rows, persona, check, status, detail):
    rows.append(dict(persona=persona, check=check, status=status, detail=detail, evidence=[]))
    print(f"{status}  {persona}  {check}  {detail}")


def write_reports(folder, project, rows):
    counts = Counter(row["status"] for row in rows)
    failures = counts["FAIL"] + counts["ROLLOUT LEAK"]
    summary = f"{counts['PASS']} passed, {failures} failed, {counts['ERROR']} errors"
    (folder / "results.json").write_text(json.dumps(dict(project=project, checks=rows), indent=2), encoding="utf-8")
    suite = ET.Element("testsuite", name=project, tests=str(len(rows)), failures=str(failures), errors=str(counts["ERROR"]))
    body = []
    for row in rows:
        case = ET.SubElement(suite, "testcase", classname=row["persona"], name=row["check"])
        status = row["status"]
        if status != "PASS":
            ET.SubElement(case, "error" if status == "ERROR" else "failure", message=row["detail"]).text = status
        if row["evidence"]:
            ET.SubElement(case, "system-out").text = "\n".join(row["evidence"])
        links = " ".join(f'<a href="{escape(path)}">{escape(Path(path).name)}</a>' for path in row["evidence"])
        cells = "".join(f"<td>{escape(row[key])}</td>" for key in ("persona", "check", "status", "detail"))
        body.append(f"<tr>{cells}<td>{links}</td></tr>")
    ET.ElementTree(suite).write(folder / "junit.xml", encoding="utf-8", xml_declaration=True)
    html = f"""<!doctype html><html lang="en"><meta charset="utf-8"><title>FlagProof report</title>
<style>body{{font:16px/1.5 system-ui;margin:4vw;color:#20382f}}table{{border-collapse:collapse}}
td,th{{border-bottom:1px solid #ccc;padding:.6em;text-align:left}}a{{color:#126646}}</style>
<h1>{escape(project)} rollout report</h1><p>{summary}</p><table><thead><tr><th>Persona</th><th>Check</th>
<th>Result</th><th>Details</th><th>Evidence</th></tr></thead><tbody>{''.join(body)}</tbody></table></html>"""
    (folder / "index.html").write_text(html, encoding="utf-8")
    print(f"{summary}. Report: {folder / 'index.html'}")
