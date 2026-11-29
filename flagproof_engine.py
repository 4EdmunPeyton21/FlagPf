"""Flagsmith environment document evaluation, rule attribution, and drift diffing."""
from __future__ import annotations

import hashlib
import re
from typing import Any

import requests


def auth_headers(token: str) -> dict[str, str]:
    """Build Flagsmith admin Authorization header from a user token or Api-Key."""
    value = token if token.startswith(("Token ", "Api-Key ")) else f"Token {token}"
    return {"Authorization": value}


def normalize_api_base(api_url: str) -> str:
    """Ensure a Flagsmith base URL ends with /api/v1 without trailing slash."""
    base = api_url.rstrip("/")
    return base if base.endswith("/api/v1") else f"{base}/api/v1"


def fetch_environment_document(api_url: str, server_key: str) -> dict[str, Any]:
    """Fetch a Flagsmith environment document using a server-side SDK key."""
    base = normalize_api_base(api_url)
    response = requests.get(
        f"{base}/environment-document/",
        headers={"X-Environment-Key": server_key},
        timeout=10,
        allow_redirects=False,
    )
    if response.status_code != 200:
        raise ValueError(f"Flagsmith environment-document returned HTTP {response.status_code}")
    data = response.json()
    if not isinstance(data, dict):
        raise ValueError("unexpected environment-document payload")
    return data


def _paged_results(payload: Any) -> list[dict[str, Any]]:
    if isinstance(payload, list):
        return payload
    if isinstance(payload, dict) and isinstance(payload.get("results"), list):
        return payload["results"]
    raise ValueError("unexpected Flagsmith paginated payload")


def fetch_admin_snapshot(api_url: str, admin_token: str, project_id: int, env_key: str) -> dict[str, Any]:
    """Fetch project segments and environment feature states via the Admin API."""
    base = normalize_api_base(api_url)
    headers = auth_headers(admin_token)
    seg_resp = requests.get(f"{base}/projects/{project_id}/segments/", headers=headers, timeout=10)
    fs_resp = requests.get(f"{base}/environments/{env_key}/featurestates/", headers=headers, timeout=10)
    if seg_resp.status_code != 200 or fs_resp.status_code != 200:
        code = seg_resp.status_code if seg_resp.status_code != 200 else fs_resp.status_code
        raise ValueError(f"Flagsmith Admin API returned HTTP {code}")
    return {
        "api_key": env_key,
        "segments": _paged_results(seg_resp.json()),
        "feature_states": _paged_results(fs_resp.json()),
    }


def _hashed_percentage(object_ids: list[str]) -> float:
    """Compute a deterministic 0..100 bucket compatible with Flagsmith percentage splits."""
    digest = hashlib.md5(",".join(object_ids).encode("utf-8")).hexdigest()
    return (int(digest, 16) % 10000) / 100.0


def _to_number(value: Any) -> float | None:
    if isinstance(value, bool) or value is None:
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _compare_in(actual: Any, expected: Any, negate: bool = False) -> bool:
    if isinstance(expected, list):
        items = [str(item).strip() for item in expected]
    else:
        items = [part.strip() for part in str(expected).split(",") if part.strip()]
    hit = actual is not None and str(actual) in items
    return (not hit) if negate else hit


def _match_condition(condition: dict[str, Any], identity: str | None, traits: dict[str, Any], seg_id: Any) -> tuple[bool, str]:
    """Evaluate a single Flagsmith segment condition and return (matched, description)."""
    prop = condition.get("property_") if "property_" in condition else condition.get("property")
    operator = str(condition.get("operator", "EQUAL")).upper()
    target = condition.get("value")
    actual = traits.get(prop) if prop is not None else None

    if operator == "PERCENTAGE_SPLIT":
        if identity is None or target is None:
            return False, f"PERCENTAGE_SPLIT({target}) requires identity"
        pct = _to_number(target)
        if pct is None:
            return False, f"PERCENTAGE_SPLIT({target}) invalid"
        bucket = _hashed_percentage([str(seg_id), str(identity)])
        return bucket < pct, f"PERCENTAGE_SPLIT({pct:g}%, bucket={bucket:.1f}%)"

    if operator == "IS_SET":
        return prop in traits and actual is not None, f"{prop} IS_SET"
    if operator == "IS_NOT_SET":
        return prop not in traits or actual is None, f"{prop} IS_NOT_SET"
    if actual is None:
        return False, f"{prop} {operator} {target!r}"

    comparators = {
        "EQUAL": lambda a, b: str(a) == str(b),
        "NOT_EQUAL": lambda a, b: str(a) != str(b),
        "CONTAINS": lambda a, b: str(b) in str(a),
        "NOT_CONTAINS": lambda a, b: str(b) not in str(a),
        "REGEX": lambda a, b: bool(re.search(str(b), str(a))),
        "IN": lambda a, b: _compare_in(a, b, negate=False),
        "NOT_IN": lambda a, b: _compare_in(a, b, negate=True),
        "GREATER_THAN": lambda a, b: (_to_number(a) is not None and _to_number(b) is not None and _to_number(a) > _to_number(b)),
        "GREATER_THAN_INCLUSIVE": lambda a, b: (_to_number(a) is not None and _to_number(b) is not None and _to_number(a) >= _to_number(b)),
        "LESS_THAN": lambda a, b: (_to_number(a) is not None and _to_number(b) is not None and _to_number(a) < _to_number(b)),
        "LESS_THAN_INCLUSIVE": lambda a, b: (_to_number(a) is not None and _to_number(b) is not None and _to_number(a) <= _to_number(b)),
    }
    fn = comparators.get(operator)
    matched = fn(actual, target) if fn else False
    return matched, f"{prop} {operator} {target!r} (got {actual!r})"


def evaluate_rule_tree(rule: dict[str, Any], identity: str | None, traits: dict[str, Any], seg_id: Any = 0) -> tuple[bool, list[str]]:
    """Evaluate a Flagsmith segment rule block (ALL, ANY, NONE) recursively."""
    rule_type = str(rule.get("type", "ALL")).upper()
    parts: list[tuple[bool, list[str]]] = []

    for cond in rule.get("conditions", []) or []:
        hit, desc = _match_condition(cond, identity, traits, seg_id)
        parts.append((hit, [desc] if hit else []))
    for sub in rule.get("rules", []) or []:
        hit, descs = evaluate_rule_tree(sub, identity, traits, seg_id)
        parts.append((hit, descs if hit else []))

    if not parts:
        return False, []
    if rule_type == "ALL":
        matched = all(hit for hit, _ in parts)
        return matched, [d for _, ds in parts for d in ds] if matched else []
    if rule_type == "ANY":
        matched = any(hit for hit, _ in parts)
        return matched, [d for hit, ds in parts if hit for d in ds]
    if rule_type == "NONE":
        matched = not any(hit for hit, _ in parts)
        return matched, [f"NONE matched ({rule_type})"] if matched else []
    return False, []


def _extract_segments(doc: dict[str, Any]) -> list[dict[str, Any]]:
    if isinstance(doc.get("segments"), list):
        return doc["segments"]
    project = doc.get("project")
    if isinstance(project, dict) and isinstance(project.get("segments"), list):
        return project["segments"]
    return []


def _segment_overrides_for_feature(doc: dict[str, Any], feature_name: str) -> list[tuple[int, dict[str, Any], dict[str, Any]]]:
    """Collect (priority, segment_dict, feature_state_dict) overrides matching feature_name."""
    segments = _extract_segments(doc)
    seg_by_id = {seg.get("id"): seg for seg in segments if seg.get("id") is not None}
    overrides: list[tuple[int, dict[str, Any], dict[str, Any]]] = []

    # Format A: environment-document nests feature_states inside each segment
    for seg in segments:
        for fs in seg.get("feature_states", []) or []:
            feat = fs.get("feature") or {}
            if feat.get("name") == feature_name:
                fs_seg = fs.get("feature_segment") or {}
                prio = fs_seg.get("priority")
                if prio is None:
                    prio = fs.get("priority", 0)
                overrides.append((int(prio), seg, fs))

    # Format B: top-level feature_states carrying feature_segment references
    for fs in doc.get("feature_states", []) or []:
        feat = fs.get("feature") or {}
        fs_seg = fs.get("feature_segment")
        if feat.get("name") == feature_name and isinstance(fs_seg, dict):
            seg_id = fs_seg.get("segment")
            seg = seg_by_id.get(seg_id)
            if seg is not None:
                prio = int(fs_seg.get("priority", 0))
                overrides.append((prio, seg, fs))

    overrides.sort(key=lambda item: item[0])
    return overrides


def segment_matches(segment: dict[str, Any], identity: str | None, traits: dict[str, Any]) -> tuple[bool, list[str]]:
    """Return whether an identity/traits satisfy a Flagsmith segment definition."""
    if identity is None:
        return False, []
    rules = segment.get("rules") or []
    if not rules:
        return False, []
    reasons: list[str] = []
    # Top-level rules on a Flagsmith segment are evaluated as ALL (AND across top-level rule blocks).
    for rule in rules:
        matched, descs = evaluate_rule_tree(rule, identity, traits, segment.get("id", 0))
        if not matched:
            return False, []
        reasons.extend(descs)
    return True, reasons


def attribute_flag(doc: dict[str, Any], feature_name: str, identity: str | None, traits: dict[str, Any]) -> str:
    """Explain which Flagsmith override or environment rule determined feature_name's state."""
    if identity is not None:
        for override in doc.get("identity_overrides", []) or []:
            if override.get("identifier") == identity:
                for fs in override.get("identity_features", []) or []:
                    if (fs.get("feature") or {}).get("name") == feature_name:
                        return (
                            f"Identity override for '{identity}' "
                            f"(enabled={fs.get('enabled')}, value={fs.get('feature_state_value')!r})"
                        )

    for priority, seg, fs in _segment_overrides_for_feature(doc, feature_name):
        matched, reasons = segment_matches(seg, identity, traits)
        if matched:
            seg_name = seg.get("name", f"segment#{seg.get('id', '?')}")
            why = "; ".join(reasons) if reasons else "matched segment rules"
            return (
                f"Segment '{seg_name}' (priority {priority}) matched [{why}] "
                f"-> enabled={fs.get('enabled')}, value={fs.get('feature_state_value')!r}"
            )

    for fs in doc.get("feature_states", []) or []:
        if (fs.get("feature") or {}).get("name") == feature_name and not fs.get("feature_segment"):
            return (
                f"Environment default (no matching segment override) "
                f"-> enabled={fs.get('enabled')}, value={fs.get('feature_state_value')!r}"
            )
    return f"No rule metadata found for '{feature_name}'"


def diff_environments(
    cases: list[Any],
    from_results: dict[str, dict[str, dict[str, Any]]],
    to_results: dict[str, dict[str, dict[str, Any]]],
    from_label: str = "staging",
    to_label: str = "production",
) -> list[dict[str, str]]:
    """Compare flag evaluations across two environments for all contract personas."""
    drift_rows: list[dict[str, str]] = []
    for case in cases:
        left_flags = from_results.get(case.name, {})
        right_flags = to_results.get(case.name, {})
        for flag_name in case.flags:
            left = left_flags.get(flag_name)
            right = right_flags.get(flag_name)
            if left is None or right is None:
                status = "DRIFT"
                detail = f"{from_label}={'missing' if left is None else left['enabled']} vs {to_label}={'missing' if right is None else right['enabled']}"
            elif left["enabled"] != right["enabled"]:
                direction = "OFF -> ON" if right["enabled"] else "ON -> OFF"
                status = "DRIFT"
                detail = f"{direction} ({from_label}={left['enabled']}, {to_label}={right['enabled']})"
            elif left.get("value") != right.get("value"):
                status = "DRIFT"
                detail = f"VALUE {from_label}={left.get('value')!r} vs {to_label}={right.get('value')!r}"
            else:
                status = "SYNCED"
                detail = f"enabled={right['enabled']} value={right.get('value')!r}"
            drift_rows.append(
                {
                    "persona": case.name,
                    "check": f"drift:{flag_name} ({from_label} vs {to_label})",
                    "status": status,
                    "detail": detail,
                    "evidence": [],
                    "attribution": "",
                }
            )
    return drift_rows
