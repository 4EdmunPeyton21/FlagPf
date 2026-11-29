"""Scan application code for Flagsmith flag usage and scaffold flagproof.yaml contracts."""
from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

import requests
import yaml

from flagproof_engine import auth_headers, fetch_environment_document, normalize_api_base


CODE_EXTENSIONS = {".py", ".js", ".jsx", ".ts", ".tsx", ".go", ".java", ".rb"}
IGNORED_DIRS = {".git", "node_modules", ".venv", "venv", "__pycache__", "dist", "build", "flagproof-reports", "tests"}

SDK_CALL_RE = re.compile(
    r"""(?:\b(?:hasFeature|isFeatureEnabled|getValue|getFeatureValue|has_feature|is_feature_enabled|get_feature_value|getFeatureFlagValue|HasFeature|GetFeatureValue)\s*\(\s*["']([A-Za-z0-9_.-]+)["']"""
    r"""|\bflags\s*(?:\[\s*|\.\s*get\(\s*)["']([A-Za-z0-9_.-]+)["'])"""
)


def scan_codebase_locations(root: Path) -> dict[str, list[dict[str, Any]]]:
    """Return mapping of Flagsmith flag names to source file and 1-based line locations."""
    found: dict[str, list[dict[str, Any]]] = {}
    if not root.exists():
        return {}
    for path in root.rglob("*"):
        if not path.is_file() or path.suffix not in CODE_EXTENSIONS:
            continue
        if any(part in IGNORED_DIRS for part in path.relative_to(root).parts):
            continue
        try:
            text = path.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            continue
        rel = path.relative_to(root).as_posix()
        for match in SDK_CALL_RE.finditer(text):
            name = match.group(1) or match.group(2)
            if name:
                line = text.count("\n", 0, match.start()) + 1
                entries = found.setdefault(name, [])
                if not any(e["file"] == rel and e["line"] == line for e in entries):
                    entries.append({"file": rel, "line": line})
    return {name: entries for name, entries in sorted(found.items())}


def scan_codebase(root: Path) -> dict[str, list[str]]:
    """Return mapping of Flagsmith flag names referenced in source files to relative file paths."""
    locs = scan_codebase_locations(root)
    return {name: sorted({entry["file"] for entry in entries}) for name, entries in locs.items()}


def export_sarif(
    rows: list[dict[str, Any]],
    locations: dict[str, list[dict[str, Any]]],
    output_path: Path,
) -> Path:
    """Write SARIF 2.1.0 diagnostics mapping leaking/failing flags to source file lines."""
    results = []
    for row in rows:
        if row.get("status") not in {"ROLLOUT LEAK", "FAIL"}:
            continue
        flag_name = str(row.get("check", ""))
        locs = locations.get(flag_name) or [{"file": "flagproof.yaml", "line": 1}]
        msg = f"{row['persona']} ({row['status']}): {row['detail']}"
        if row.get("attribution"):
            msg += f" | Root cause: {row['attribution']}"
        for loc in locs:
            results.append(
                {
                    "ruleId": f"flagproof/{row['status'].lower().replace(' ', '-')}",
                    "level": "error",
                    "message": {"text": msg},
                    "locations": [
                        {
                            "physicalLocation": {
                                "artifactLocation": {"uri": loc["file"]},
                                "region": {"startLine": loc["line"]},
                            }
                        }
                    ],
                }
            )
    sarif = {
        "$schema": "https://json.schemastore.org/sarif-2.1.0.json",
        "version": "2.1.0",
        "runs": [
            {
                "tool": {
                    "driver": {
                        "name": "FlagProof",
                        "informationUri": "https://github.com/4EdmunPeyton21/FlagPf",
                        "rules": [
                            {"id": "flagproof/rollout-leak", "shortDescription": {"text": "Flagsmith rollout leak detected"}},
                            {"id": "flagproof/fail", "shortDescription": {"text": "FlagProof contract expectation failed"}},
                        ],
                    }
                },
                "results": results,
            }
        ],
    }
    output_path.write_text(json.dumps(sarif, indent=2), encoding="utf-8")
    return output_path


def compute_coverage(scanned_flags: dict[str, list[str]], cases: list[Any], extra_flags: list[str] | None = None) -> dict[str, Any]:
    """Compare flags tested in contract cases against flags detected in code and Flagsmith."""
    tested = {name for case in cases for name in case.flags}
    universe = set(scanned_flags) | set(extra_flags or []) | tested
    covered = sorted(universe & tested)
    uncovered = sorted(universe - tested)
    total = len(universe)
    pct = round((len(covered) / total) * 100.0, 1) if total else 100.0
    return {
        "covered": covered,
        "uncovered": uncovered,
        "tested_count": len(covered),
        "total_count": total,
        "coverage_pct": pct,
        "locations": scanned_flags,
    }


def _collect_traits_from_rules(rules: list[dict[str, Any]]) -> dict[str, Any]:
    """Synthesize representative trait key/value pairs from Flagsmith segment conditions."""
    traits: dict[str, Any] = {}
    for rule in rules or []:
        for cond in rule.get("conditions", []) or []:
            prop = cond.get("property_") if "property_" in cond else cond.get("property")
            val = cond.get("value")
            op = str(cond.get("operator", "EQUAL")).upper()
            if not prop or op in {"IS_NOT_SET", "PERCENTAGE_SPLIT"}:
                continue
            if op == "IS_SET":
                traits.setdefault(prop, "present")
            elif op == "NOT_EQUAL":
                traits.setdefault(prop, f"not_{val}")
            elif op in {"IN", "NOT_IN"}:
                first = str(val).split(",")[0].strip()
                traits.setdefault(prop, first if op == "IN" else "other")
            elif op in {"GREATER_THAN", "GREATER_THAN_INCLUSIVE"}:
                traits.setdefault(prop, float(val) + 1 if _is_num(val) else val)
            elif op in {"LESS_THAN", "LESS_THAN_INCLUSIVE"}:
                traits.setdefault(prop, float(val) - 1 if _is_num(val) else val)
            elif val is not None:
                traits.setdefault(prop, val)
        traits.update(_collect_traits_from_rules(rule.get("rules", [])))
    return traits


def _is_num(val: Any) -> bool:
    try:
        float(val)
        return True
    except (TypeError, ValueError):
        return False


def _slug(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-") or "persona"


def scaffold_contract(
    *,
    project_name: str,
    api_url: str,
    environment_key: str,
    base_url: str | None = None,
    server_key: str | None = None,
    admin_token: str | None = None,
    project_id: int | None = None,
    root: Path | None = None,
) -> dict[str, Any]:
    """Inspect a live Flagsmith environment and repo source code to generate a flagproof.yaml dict."""
    base = normalize_api_base(api_url)
    resp = requests.get(f"{base}/flags/", headers={"X-Environment-Key": environment_key}, timeout=10)
    if resp.status_code != 200:
        raise ValueError(f"Flagsmith /flags/ returned HTTP {resp.status_code}")
    raw_flags = resp.json()
    if not isinstance(raw_flags, list):
        raise ValueError("unexpected Flagsmith /flags/ response")

    flag_defaults: dict[str, Any] = {}
    for item in raw_flags:
        name = (item.get("feature") or {}).get("name")
        if not name:
            continue
        enabled = bool(item.get("enabled", False))
        val = item.get("feature_state_value")
        flag_defaults[name] = {"enabled": enabled, "value": val} if val not in (None, "") else enabled

    scanned = scan_codebase(root) if root else {}
    for code_flag in scanned:
        flag_defaults.setdefault(code_flag, False)

    if not flag_defaults:
        flag_defaults["example_flag"] = False

    cases: list[dict[str, Any]] = [
        {"name": "anonymous-visitor", "identity": None, "flags": dict(flag_defaults)}
    ]

    segments: list[dict[str, Any]] = []
    if server_key:
        doc = fetch_environment_document(api_url, server_key)
        segments = doc.get("segments") or (doc.get("project") or {}).get("segments") or []
    elif admin_token and project_id:
        seg_resp = requests.get(
            f"{base}/projects/{project_id}/segments/",
            headers=auth_headers(admin_token),
            timeout=10,
        )
        if seg_resp.status_code == 200:
            body = seg_resp.json()
            segments = body.get("results", body) if isinstance(body, dict) else body

    seen_names = {"anonymous-visitor"}
    for seg in segments:
        seg_name = seg.get("name") or f"segment-{seg.get('id', '1')}"
        case_name = _slug(seg_name)
        if case_name in seen_names:
            continue
        seen_names.add(case_name)
        traits = _collect_traits_from_rules(seg.get("rules") or [])
        seg_flags = dict(flag_defaults)
        for fs in seg.get("feature_states", []) or []:
            fname = (fs.get("feature") or {}).get("name")
            if fname in seg_flags:
                val = fs.get("feature_state_value")
                seg_flags[fname] = {"enabled": bool(fs.get("enabled")), "value": val} if val not in (None, "") else bool(fs.get("enabled"))
        cases.append(
            {
                "name": case_name,
                "identity": f"flagproof_{case_name.replace('-', '_')}",
                "traits": traits,
                "flags": seg_flags,
            }
        )

    if len(cases) == 1:
        cases.append(
            {
                "name": "sample-user",
                "identity": "flagproof_sample_user",
                "traits": {"user_type": "standard"},
                "flags": dict(flag_defaults),
            }
        )

    contract: dict[str, Any] = {
        "project": {"name": project_name, **({"base_url": base_url} if base_url else {})},
        "flagsmith": {
            "api_url": "${FLAGSMITH_API_URL}",
            "environment_key": "${FLAGSMITH_ENVIRONMENT_KEY}",
        },
        "tests": cases,
    }
    return contract


def dump_contract_yaml(contract: dict[str, Any]) -> str:
    """Serialize a scaffolded contract dictionary into clean YAML."""
    return yaml.safe_dump(contract, sort_keys=False, default_flow_style=False)
