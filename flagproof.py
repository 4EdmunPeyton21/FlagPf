"""FlagProof CLI: persona rollout verification, rule attribution, drift diffing, split auditing, and guardrails."""
from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import sys
import webbrowser
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from tempfile import mkdtemp
from threading import Thread
from typing import Annotated, Any, Literal
from urllib.parse import urlsplit

import requests
import yaml
from pydantic import BaseModel, ConfigDict, Field, StringConstraints, ValidationError, model_validator

from flagproof_engine import (
    attribute_flag,
    diff_environments,
    fetch_admin_snapshot,
    fetch_environment_document,
    normalize_api_base,
)
from flagproof_reports import colorize, record, write_reports
from flagproof_scanner import compute_coverage, dump_contract_yaml, export_sarif, scan_codebase, scan_codebase_locations, scaffold_contract


Name = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]


class Schema(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class Project(Schema):
    name: Name
    base_url: Name | None = None


class Connection(Schema):
    api_url: Name
    environment_key: Name
    environments: dict[Name, Name] = Field(default_factory=dict)
    server_key: Name | None = None
    admin_token: Name | None = None
    project_id: int | Name | None = None


class Assertion(Schema):
    selector: Name
    state: Literal["visible", "hidden"]


class Browser(Schema):
    path: Name
    assertions: list[Assertion] = Field(min_length=1)
    headers: dict[Name, str] = Field(default_factory=dict)
    cookies: list[dict[str, Any]] = Field(default_factory=list)
    local_storage: dict[Name, str | bool | int | float] = Field(default_factory=dict)
    intercept: bool = False
    persona_query_param: str | None = "persona"


class Chaos(Schema):
    path: Name | None = None
    assertions: list[Assertion] = Field(default_factory=list)


class FlagExpectation(Schema):
    enabled: bool
    value: str | int | float | bool | dict[str, Any] | list[Any] | None = None
    value_regex: str | None = None
    json_keys: list[Name] | None = None


class Case(Schema):
    name: Name
    identity: Name | None
    traits: dict[Name, str | bool | int | float] = Field(default_factory=dict)
    flags: dict[Name, bool | FlagExpectation] = Field(min_length=1)
    browser: Browser | None = None
    chaos: Chaos | None = None

    @model_validator(mode="after")
    def check_anonymous(self):
        if self.identity is None and self.traits:
            raise ValueError("anonymous tests cannot supply traits")
        return self


class Contract(Schema):
    project: Project
    flagsmith: Connection
    tests: list[Case] = Field(min_length=1)

    @model_validator(mode="after")
    def unique_names(self):
        if len({case.name for case in self.tests}) != len(self.tests):
            raise ValueError("test names must be unique")
        return self


def setting(value: str) -> str:
    """Resolve an exact ${ENV_VAR} placeholder from environment variables."""
    ref = re.fullmatch(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}", value)
    if ref:
        resolved = os.getenv(ref[1])
        if not resolved:
            raise ValueError(f"set environment variable {ref[1]}")
        return resolved
    return value


def _optional_setting(value: str | int | None) -> str | None:
    if value is None:
        return None
    if isinstance(value, int):
        return str(value)
    ref = re.fullmatch(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}", value)
    if ref:
        return os.getenv(ref[1]) or None
    return value


def _validate_http_url(raw: str, label: str) -> str:
    cleaned = raw.rstrip("/")
    parsed = urlsplit(cleaned)
    if parsed.scheme not in {"http", "https"} or not parsed.hostname or parsed.username is not None or parsed.query or parsed.fragment:
        raise ValueError(f"{label} must be an HTTP(S) base URL")
    return cleaned


def evaluate_detailed(base: str, key: str, case: Case) -> dict[str, dict[str, Any]]:
    """Evaluate a synthetic persona against Flagsmith and return {flag: {enabled, value}}."""
    headers = {"X-Environment-Key": key}
    options: dict[str, Any] = dict(headers=headers, timeout=10, allow_redirects=False)
    if case.identity is None:
        response = requests.get(base + "/flags/", **options)
    else:
        traits = [{"trait_key": k, "trait_value": v} for k, v in case.traits.items()]
        body = {"identifier": case.identity, "traits": traits, "transient": True}
        response = requests.post(base + "/identities/", json=body, **options)
    if response.status_code != 200:
        raise ValueError(f"Flagsmith returned HTTP {response.status_code}")
    try:
        data = response.json()
        flags = data if case.identity is None else data["flags"]
        if not isinstance(flags, list):
            raise TypeError
        result: dict[str, dict[str, Any]] = {}
        for flag in flags:
            name, enabled = flag["feature"]["name"], flag["enabled"]
            if not isinstance(name, str) or type(enabled) is not bool or name in result:
                raise TypeError
            result[name] = {"enabled": enabled, "value": flag.get("feature_state_value")}
        return result
    except (ValueError, KeyError, TypeError) as exc:
        raise ValueError("unexpected Flagsmith response") from exc


def evaluate(base: str, key: str, case: Case) -> dict[str, bool]:
    """Evaluate a synthetic persona and return boolean flag states (demo_shop compatible)."""
    return {name: state["enabled"] for name, state in evaluate_detailed(base, key, case).items()}


def _load_attribution_doc(
    contract: Contract,
    base: str,
    primary_key: str,
    document_path: Path | None,
) -> dict[str, Any] | None:
    if document_path:
        return json.loads(document_path.read_text(encoding="utf-8"))
    server_key = _optional_setting(contract.flagsmith.server_key) or os.getenv("FLAGSMITH_SERVER_KEY")
    if server_key:
        try:
            return fetch_environment_document(base, server_key)
        except (requests.RequestException, ValueError):
            pass
    admin_token = _optional_setting(contract.flagsmith.admin_token) or os.getenv("FLAGSMITH_ADMIN_TOKEN")
    project_id = _optional_setting(contract.flagsmith.project_id) or os.getenv("FLAGSMITH_PROJECT_ID")
    if admin_token and project_id:
        try:
            return fetch_admin_snapshot(base, admin_token, int(project_id), primary_key)
        except (requests.RequestException, ValueError):
            pass
    return None


def _check_flag_expectation(
    rows: list[dict[str, Any]],
    case: Case,
    name: str,
    expectation: bool | FlagExpectation,
    actual_state: dict[str, Any] | None,
    doc: dict[str, Any] | None,
) -> None:
    expected_enabled = expectation if isinstance(expectation, bool) else expectation.enabled
    actual_enabled = None if actual_state is None else actual_state["enabled"]
    actual_val = None if actual_state is None else actual_state.get("value")

    if actual_enabled != expected_enabled:
        status = "ROLLOUT LEAK" if actual_enabled is True else "FAIL"
        detail = f"expected={expected_enabled} actual={actual_enabled if actual_enabled is not None else 'missing'}"
        attribution = attribute_flag(doc, name, case.identity, case.traits) if doc else ""
        record(rows, case.name, name, status, detail, attribution=attribution)
        return

    if isinstance(expectation, FlagExpectation):
        if "value" in expectation.model_fields_set and actual_val != expectation.value:
            attr = attribute_flag(doc, name, case.identity, case.traits) if doc else ""
            record(rows, case.name, name, "FAIL", f"expected value={expectation.value!r} actual={actual_val!r}", attribution=attr)
            return
        if expectation.value_regex is not None:
            if actual_val is None or not re.search(expectation.value_regex, str(actual_val)):
                attr = attribute_flag(doc, name, case.identity, case.traits) if doc else ""
                record(rows, case.name, name, "FAIL", f"value {actual_val!r} did not match /{expectation.value_regex}/", attribution=attr)
                return
        if expectation.json_keys is not None:
            try:
                parsed = actual_val if isinstance(actual_val, dict) else json.loads(str(actual_val))
                missing = [k for k in expectation.json_keys if not isinstance(parsed, dict) or k not in parsed]
            except (ValueError, TypeError):
                missing = list(expectation.json_keys)
            if missing:
                record(rows, case.name, name, "FAIL", f"missing JSON keys {missing} in value={actual_val!r}")
                return

    detail = f"expected={expected_enabled} actual={actual_enabled}"
    if isinstance(expectation, FlagExpectation) and (
        "value" in expectation.model_fields_set or expectation.value_regex or expectation.json_keys
    ):
        detail += f" value={actual_val!r}"
    record(rows, case.name, name, "PASS", detail)


def _resolve_env_key(contract: Contract, env_name_or_key: str) -> tuple[str, str]:
    if env_name_or_key in contract.flagsmith.environments:
        return env_name_or_key, setting(contract.flagsmith.environments[env_name_or_key])
    env_map = {
        "development": "FLAGSMITH_ENVIRONMENT_KEY",
        "dev": "FLAGSMITH_ENVIRONMENT_KEY",
        "staging": "FLAGSMITH_STAGING_KEY",
        "production": "FLAGSMITH_PROD_KEY",
        "prod": "FLAGSMITH_PROD_KEY",
    }
    var = env_map.get(env_name_or_key.lower())
    if var and os.getenv(var):
        return env_name_or_key, os.environ[var]
    return env_name_or_key, setting(env_name_or_key)


def _evaluate_env_map(base: str, key: str, cases: list[Case]) -> dict[str, dict[str, dict[str, Any]]]:
    return {case.name: evaluate_detailed(base, key, case) for case in cases}


def execute_contract(
    config_path: Path,
    *,
    browser: bool = False,
    intercept: bool = False,
    chaos: bool = False,
    compare_env: str | None = None,
    fail_on_drift: bool = False,
    scan_root: Path | None = None,
    document_path: Path | None = None,
    report_dir: Path | None = None,
    sarif_path: Path | None = None,
) -> dict[str, Any]:
    """Run FlagProof verification for a contract file and return structured results."""
    contract = Contract.model_validate(yaml.safe_load(config_path.read_text(encoding="utf-8-sig")))
    base = normalize_api_base(_validate_http_url(setting(contract.flagsmith.api_url), "api_url"))
    key = setting(contract.flagsmith.environment_key)

    rows: list[dict[str, Any]] = []
    previews: list[dict[str, str]] = []
    drift_rows: list[dict[str, Any]] | None = None
    folder: Path | None = None
    browser_cases = [case for case in contract.tests if case.browser]
    evaluated_by_case: dict[str, dict[str, dict[str, Any]]] = {}
    doc = _load_attribution_doc(contract, base, key, document_path)

    try:
        if browser or report_dir:
            root = report_dir or Path("flagproof-reports")
            root.mkdir(parents=True, exist_ok=True)
            prefix = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ-")
            folder = Path(mkdtemp(dir=root, prefix=prefix))

        for case in contract.tests:
            try:
                flags = evaluate_detailed(base, key, case)
                evaluated_by_case[case.name] = flags
            except (requests.RequestException, ValueError) as exc:
                detail = type(exc).__name__ if isinstance(exc, requests.RequestException) else str(exc)
                record(rows, case.name, "Flagsmith", "ERROR", detail)
                continue
            for name, expectation in case.flags.items():
                _check_flag_expectation(rows, case, name, expectation, flags.get(name), doc)

        if compare_env:
            if ":" in compare_env:
                left_ref, right_ref = compare_env.split(":", 1)
                left_label, left_key = _resolve_env_key(contract, left_ref)
                right_label, right_key = _resolve_env_key(contract, right_ref)
                left_eval = _evaluate_env_map(base, left_key, contract.tests)
                right_eval = _evaluate_env_map(base, right_key, contract.tests)
            else:
                left_label = "primary"
                right_label, right_key = _resolve_env_key(contract, compare_env)
                left_eval = evaluated_by_case
                right_eval = _evaluate_env_map(base, right_key, contract.tests)
            drift_rows = diff_environments(contract.tests, left_eval, right_eval, left_label, right_label)
            for d in drift_rows:
                print(f"{colorize(d['status'])}  {d['persona']}  {d['check']}  {d['detail']}")
            if fail_on_drift and any(d["status"] == "DRIFT" for d in drift_rows):
                rows.append({"persona": "drift", "check": f"{left_label}-vs-{right_label}", "status": "FAIL", "detail": "Environment drift detected", "attribution": "", "evidence": []})

        if browser:
            from flagproof_browser import run_browser

            if not browser_cases:
                record(rows, "runner", "browser", "ERROR", "No browser assertions in contract")
            else:
                app_url = _validate_http_url(setting(contract.project.base_url or ""), "project.base_url")
                run_browser(
                    browser_cases,
                    app_url,
                    folder,
                    rows,
                    evaluated_by_case=evaluated_by_case,
                    intercept=intercept,
                    chaos=chaos,
                    previews=previews,
                )
    except (OSError, ValueError) as exc:
        record(rows, "runner", "configuration", "ERROR", str(exc))

    scan_target = scan_root or config_path.parent
    coverage = compute_coverage(scan_codebase(scan_target), contract.tests) if folder else None
    if folder:
        write_reports(
            folder,
            contract.project.name,
            rows,
            coverage=coverage,
            drift_rows=drift_rows,
            previews=previews if browser else None,
        )
        export_sarif(rows, scan_codebase_locations(scan_target), folder / "results.sarif")
    if sarif_path:
        export_sarif(rows, scan_codebase_locations(scan_target), sarif_path)

    leaked_personas = sorted({r["persona"] for r in rows if r["status"] == "ROLLOUT LEAK"})
    if leaked_personas:
        total_personas = len(contract.tests)
        print(
            f"{colorize('ROLLOUT LEAK')}  Blast radius: {len(leaked_personas)}/{total_personas} "
            f"personas affected ({', '.join(leaked_personas)})"
        )

    if any(row["status"] == "ERROR" for row in rows):
        exit_code = 2
    else:
        exit_code = int(any(row["status"] != "PASS" for row in rows))
    return {"exit_code": exit_code, "rows": rows, "drift_rows": drift_rows, "coverage": coverage, "report_folder": folder}


def run_doctor(config_path: Path) -> tuple[int, list[dict[str, str]]]:
    """Verify Flagsmith connectivity, contract validity, Playwright Chromium, and codebase coverage."""
    checks: list[dict[str, str]] = []

    def add(name: str, status: str, detail: str) -> None:
        checks.append({"name": name, "status": status, "detail": detail})
        print(f"{colorize(status)}  {name}  {detail}")

    py_ok = sys.version_info >= (3, 12)
    add("python", "PASS" if py_ok else "FAIL", f"{sys.version.split()[0]} (requires >=3.12)")

    contract: Contract | None = None
    try:
        contract = Contract.model_validate(yaml.safe_load(config_path.read_text(encoding="utf-8-sig")))
        add("contract", "PASS", f"{config_path} ({len(contract.tests)} persona cases)")
    except (ValidationError, yaml.YAMLError, OSError) as exc:
        add("contract", "FAIL", str(exc))

    if contract is not None:
        try:
            api_url = _validate_http_url(setting(contract.flagsmith.api_url), "api_url")
            key = setting(contract.flagsmith.environment_key)
            resp = requests.get(
                f"{normalize_api_base(api_url)}/flags/",
                headers={"X-Environment-Key": key},
                timeout=5,
            )
            if resp.status_code == 200:
                add("flagsmith", "PASS", f"Connected to {api_url} ({len(resp.json())} flags)")
            else:
                add("flagsmith", "FAIL", f"{api_url}/api/v1/flags/ returned HTTP {resp.status_code}")
        except (requests.RequestException, ValueError) as exc:
            add("flagsmith", "FAIL", str(exc))

        server_key = _optional_setting(contract.flagsmith.server_key) or os.getenv("FLAGSMITH_SERVER_KEY")
        admin_tok = _optional_setting(contract.flagsmith.admin_token) or os.getenv("FLAGSMITH_ADMIN_TOKEN")
        add(
            "attribution",
            "PASS" if (server_key or admin_tok) else "DRIFT",
            "server_key/admin_token configured" if (server_key or admin_tok) else "set FLAGSMITH_SERVER_KEY for live rule attribution",
        )
        cov = compute_coverage(scan_codebase(config_path.parent), contract.tests)
        add("coverage", "PASS", f"{cov['tested_count']}/{cov['total_count']} flags covered ({cov['coverage_pct']}%)")

    try:
        import playwright.sync_api  # noqa: F401

        add("playwright", "PASS", "Playwright installed")
    except ImportError:
        add("playwright", "DRIFT", "Install .[browser] and run playwright install chromium")

    docker_bin = shutil.which("docker")
    add("docker", "PASS" if docker_bin else "DRIFT", docker_bin or "docker not found in PATH")

    failed = any(c["status"] == "FAIL" for c in checks)
    return (1 if failed else 0), checks


def run_demo(
    config_path: Path,
    *,
    port: int = 8080,
    report_dir: Path = Path("flagproof-reports"),
    open_browser: bool = True,
) -> int:
    """Start demo_shop in-process, verify all personas in Chromium, and open the HTML proof report."""
    from werkzeug.serving import make_server

    from demo_shop import app as shop_app

    server = make_server("127.0.0.1", port, shop_app, threaded=True)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        raw = yaml.safe_load(config_path.read_text(encoding="utf-8-sig"))
        raw["project"]["base_url"] = f"http://127.0.0.1:{server.server_port}"
        temp_dir = Path(mkdtemp(prefix="flagproof-demo-"))
        temp_cfg = temp_dir / "demo.yaml"
        temp_cfg.write_text(yaml.safe_dump(raw), encoding="utf-8")
        result = execute_contract(temp_cfg, browser=True, report_dir=report_dir, scan_root=config_path.parent)
        folder = result.get("report_folder")
        if open_browser and folder:
            webbrowser.open((Path(folder) / "index.html").resolve().as_uri())
        return int(result["exit_code"])
    finally:
        server.shutdown()
        thread.join()
        server.server_close()


def run_split_audit(
    api_url: str,
    env_key: str,
    flag_name: str,
    *,
    samples: int = 200,
    expected: dict[str, float] | None = None,
    tolerance: float = 10.0,
    check_determinism: bool = True,
    report_dir: Path | None = None,
) -> tuple[int, dict[str, Any]]:
    """Audit multivariate / A/B traffic bucketing across N transient Flagsmith identities."""
    base = normalize_api_base(_validate_http_url(api_url, "api_url"))
    headers = {"X-Environment-Key": env_key}
    counts: Counter[str] = Counter()
    sample_first: dict[str, str] = {}
    deterministic = True

    for idx in range(samples):
        ident = f"flagproof_split_{idx:04d}"
        resp = requests.post(
            f"{base}/identities/",
            json={"identifier": ident, "traits": [], "transient": True},
            headers=headers,
            timeout=10,
        )
        if resp.status_code != 200:
            raise ValueError(f"Flagsmith returned HTTP {resp.status_code} during split audit")
        flags = {f["feature"]["name"]: f for f in resp.json().get("flags", [])}
        if flag_name not in flags:
            raise ValueError(f"Flag '{flag_name}' not found in Flagsmith environment")
        entry = flags[flag_name]
        variant = str(entry.get("feature_state_value") if entry.get("feature_state_value") not in (None, "") else entry["enabled"])
        counts[variant] += 1
        if idx < min(10, samples):
            sample_first[ident] = variant

    if check_determinism:
        for ident, first_variant in sample_first.items():
            resp = requests.post(
                f"{base}/identities/",
                json={"identifier": ident, "traits": [], "transient": True},
                headers=headers,
                timeout=10,
            )
            flags = {f["feature"]["name"]: f for f in resp.json().get("flags", [])}
            entry = flags[flag_name]
            second_variant = str(entry.get("feature_state_value") if entry.get("feature_state_value") not in (None, "") else entry["enabled"])
            if second_variant != first_variant:
                deterministic = False

    distribution: dict[str, dict[str, Any]] = {}
    passed = deterministic
    all_variants = set(counts) | set(expected or {})
    for variant in sorted(all_variants):
        cnt = counts.get(variant, 0)
        pct = (cnt / samples) * 100.0 if samples else 0.0
        exp_pct = (expected or {}).get(variant)
        if exp_pct is not None and abs(pct - exp_pct) > tolerance:
            passed = False
        distribution[variant] = {"count": cnt, "pct": pct, "expected": exp_pct}
        exp_note = f" (expected {exp_pct:.1f}% +/- {tolerance:.1f}%)" if exp_pct is not None else ""
        print(f"SPLIT  {flag_name}  variant={variant!r}  {cnt}/{samples} ({pct:.1f}%){exp_note}")

    status = "PASS" if passed else "FAIL"
    print(f"{status}  {flag_name}  determinism={'OK' if deterministic else 'DRIFTED'}")
    report = {"flag": flag_name, "samples": samples, "deterministic": deterministic, "status": status, "distribution": distribution}

    if report_dir:
        report_dir.mkdir(parents=True, exist_ok=True)
        folder = Path(mkdtemp(dir=report_dir, prefix=datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ-")))
        row = {"persona": "split-audit", "check": flag_name, "status": status, "detail": f"{samples} samples, deterministic={deterministic}", "attribution": "", "evidence": []}
        write_reports(folder, flag_name, [row], split_report=report)
    return (0 if passed else 1), report


def _parse_expect(raw: str | None) -> dict[str, float] | None:
    if not raw:
        return None
    parsed: dict[str, float] = {}
    for item in raw.split(","):
        if "=" not in item:
            raise ValueError("--expect items must be variant=percent pairs")
        k, v = item.split("=", 1)
        parsed[k.strip()] = float(v.strip())
    return parsed


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Verify persona rollouts, drift, webhooks, and splits against Flagsmith")
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("validate").add_argument("config", nargs="?", default="flagproof.yaml")

    run = sub.add_parser("run")
    run.add_argument("--config", default="flagproof.yaml")
    run.add_argument("--browser", action="store_true", help="Verify browser assertions and save evidence")
    run.add_argument("--intercept", action="store_true", help="Inject Flagsmith responses via Playwright network interception")
    run.add_argument("--chaos", action="store_true", help="Verify app fallback when Flagsmith returns HTTP 503")
    run.add_argument("--compare-env", help="Compare against another environment key or name (e.g. staging:production)")
    run.add_argument("--fail-on-drift", action="store_true", help="Exit with code 1 when environment drift is found")
    run.add_argument("--scan-root", type=Path, help="Codebase root for Flag Coverage scanning")
    run.add_argument("--document", type=Path, help="Optional Flagsmith environment-document JSON for offline attribution")
    run.add_argument("--report-dir", type=Path, help="Parent directory for per-run HTML, JSON, Markdown, and JUnit reports")
    run.add_argument("--sarif", type=Path, help="Write SARIF 2.1.0 diagnostics file for IDE/GitHub integration")

    diff = sub.add_parser("diff", help="Compare persona flag evaluations across two Flagsmith environments")
    diff.add_argument("--config", default="flagproof.yaml")
    diff.add_argument("--from-env", default="staging")
    diff.add_argument("--to-env", default="production")
    diff.add_argument("--fail-on-drift", action="store_true")
    diff.add_argument("--report-dir", type=Path)

    split = sub.add_parser("audit-split", help="Audit multivariate A/B traffic bucketing across transient identities")
    split.add_argument("flag", help="Feature flag name to audit")
    split.add_argument("--config", default="flagproof.yaml")
    split.add_argument("--samples", type=int, default=200)
    split.add_argument("--expect", help="Expected variant percentages, e.g. compact=50,stepped=50")
    split.add_argument("--tolerance", type=float, default=10.0)
    split.add_argument("--report-dir", type=Path)

    init = sub.add_parser("init", help="Scaffold flagproof.yaml from live Flagsmith and codebase SDK calls")
    init.add_argument("--api-url", default=os.getenv("FLAGSMITH_API_URL", "http://localhost:8000"))
    init.add_argument("--environment-key", default=os.getenv("FLAGSMITH_ENVIRONMENT_KEY", ""))
    init.add_argument("--server-key", default=os.getenv("FLAGSMITH_SERVER_KEY"))
    init.add_argument("--admin-token", default=os.getenv("FLAGSMITH_ADMIN_TOKEN"))
    init.add_argument("--project-id", type=int, default=int(os.getenv("FLAGSMITH_PROJECT_ID")) if os.getenv("FLAGSMITH_PROJECT_ID", "").isdigit() else None)
    init.add_argument("--project-name", default=Path.cwd().name)
    init.add_argument("--base-url")
    init.add_argument("--root", type=Path, default=Path.cwd())
    init.add_argument("--output", type=Path, default=Path("flagproof.yaml"))
    init.add_argument("--force", action="store_true")

    boot = sub.add_parser("bootstrap", help="Seed self-hosted Flagsmith with demo flags, segments, and environments")
    boot.add_argument("--api-url", default="http://localhost:8000")
    boot.add_argument("--leak", action="store_true", help="Seed the broad country=IN segment to demonstrate a rollout leak")
    boot.add_argument("--no-drift", action="store_true", help="Keep Production synced with Staging instead of seeding drift")
    boot.add_argument("--webhook-url", help="Optional FlagProof webhook URL to register in Development")
    boot.add_argument("--webhook-secret", help="Optional HMAC secret for Flagsmith webhooks")
    boot.add_argument("--wait", type=int, default=45)
    boot.add_argument("--env-file", type=Path, default=Path(".env.flagproof"))

    hook = sub.add_parser("webhook", help="Start Flagsmith webhook guardrail server")
    hook.add_argument("--config", default="flagproof.yaml")
    hook.add_argument("--host", default="127.0.0.1")
    hook.add_argument("--port", type=int, default=8090)
    hook.add_argument("--browser", action="store_true")
    hook.add_argument("--intercept", action="store_true")
    hook.add_argument("--auto-revert", action="store_true")
    hook.add_argument("--secret")
    hook.add_argument("--notify-url", default=os.getenv("FLAGPROOF_NOTIFY_URL"), help="Slack or Discord incoming webhook URL")
    hook.add_argument("--report-dir", type=Path, default=Path("flagproof-reports"))

    doc_cmd = sub.add_parser("doctor", help="Check Flagsmith connectivity, config, Playwright, and codebase coverage")
    doc_cmd.add_argument("--config", default="flagproof.yaml")

    demo_cmd = sub.add_parser("demo", help="Launch demo_shop, verify in Chromium, and open the proof report")
    demo_cmd.add_argument("--config", default="flagproof.yaml")
    demo_cmd.add_argument("--port", type=int, default=8080)
    demo_cmd.add_argument("--report-dir", type=Path, default=Path("flagproof-reports"))
    demo_cmd.add_argument("--no-open", action="store_true")
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)

    if args.command == "bootstrap":
        from flagproof_bootstrap import bootstrap_flagsmith

        try:
            info = bootstrap_flagsmith(
                args.api_url,
                leak_mode=args.leak,
                seed_drift=not args.no_drift,
                webhook_url=args.webhook_url,
                webhook_secret=args.webhook_secret,
                wait_seconds=args.wait,
                env_file=args.env_file,
            )
            print("Bootstrapped self-hosted Flagsmith:")
            for k, v in info.items():
                print(f"  {k}={v}")
            return 0
        except (requests.RequestException, TimeoutError, ValueError) as exc:
            print(f"Bootstrap error: {exc}", file=sys.stderr)
            return 2

    if args.command == "init":
        if not args.environment_key:
            print("Configuration error: pass --environment-key or set FLAGSMITH_ENVIRONMENT_KEY", file=sys.stderr)
            return 2
        if args.output.exists() and not args.force:
            print(f"Refusing to overwrite existing {args.output}; pass --force", file=sys.stderr)
            return 2
        try:
            scaffold = scaffold_contract(
                project_name=args.project_name,
                api_url=args.api_url,
                environment_key=args.environment_key,
                base_url=args.base_url,
                server_key=args.server_key,
                admin_token=args.admin_token,
                project_id=args.project_id,
                root=args.root,
            )
            args.output.write_text(dump_contract_yaml(scaffold), encoding="utf-8")
            print(f"Wrote {args.output} ({len(scaffold['tests'])} persona cases)")
            return 0
        except (requests.RequestException, OSError, ValueError) as exc:
            print(f"Init error: {exc}", file=sys.stderr)
            return 2

    if args.command == "doctor":
        code, _ = run_doctor(Path(args.config))
        return code

    if args.command == "demo":
        try:
            return run_demo(
                Path(args.config),
                port=args.port,
                report_dir=args.report_dir,
                open_browser=not args.no_open,
            )
        except (OSError, ValueError, yaml.YAMLError) as exc:
            print(f"Demo error: {exc}", file=sys.stderr)
            return 2

    try:
        raw_cfg = yaml.safe_load(Path(args.config).read_text(encoding="utf-8-sig"))
        contract = Contract.model_validate(raw_cfg)
        if args.command == "validate":
            print(f"Valid contract: {len(contract.tests)} cases")
            return 0
        _validate_http_url(setting(contract.flagsmith.api_url), "api_url")
        setting(contract.flagsmith.environment_key)
    except ValidationError as exc:
        for problem in exc.errors(include_input=False):
            print(".".join(map(str, problem["loc"])), problem["msg"], file=sys.stderr)
        return 2
    except yaml.YAMLError as exc:
        mark = getattr(exc, "problem_mark", None)
        print(f"Invalid YAML at line {mark.line + 1}" if mark else "Invalid YAML", file=sys.stderr)
        return 2
    except (OSError, ValueError) as exc:
        print(f"Configuration error: {exc}", file=sys.stderr)
        return 2

    if args.command == "run":
        result = execute_contract(
            Path(args.config),
            browser=args.browser,
            intercept=args.intercept,
            chaos=args.chaos,
            compare_env=args.compare_env,
            fail_on_drift=args.fail_on_drift,
            scan_root=args.scan_root,
            document_path=args.document,
            report_dir=args.report_dir,
            sarif_path=args.sarif,
        )
        return int(result["exit_code"])

    if args.command == "diff":
        base = normalize_api_base(setting(contract.flagsmith.api_url))
        try:
            left_label, left_key = _resolve_env_key(contract, args.from_env)
            right_label, right_key = _resolve_env_key(contract, args.to_env)
            left_eval = _evaluate_env_map(base, left_key, contract.tests)
            right_eval = _evaluate_env_map(base, right_key, contract.tests)
            drift_rows = diff_environments(contract.tests, left_eval, right_eval, left_label, right_label)
            for d in drift_rows:
                print(f"{d['status']}  {d['persona']}  {d['check']}  {d['detail']}")
            drifted = any(d["status"] == "DRIFT" for d in drift_rows)
            if args.report_dir:
                args.report_dir.mkdir(parents=True, exist_ok=True)
                folder = Path(mkdtemp(dir=args.report_dir, prefix=datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ-")))
                write_reports(folder, contract.project.name, [], drift_rows=drift_rows)
            return 1 if (args.fail_on_drift and drifted) else 0
        except (requests.RequestException, OSError, ValueError) as exc:
            print(f"Diff error: {exc}", file=sys.stderr)
            return 2

    if args.command == "audit-split":
        try:
            code, _ = run_split_audit(
                setting(contract.flagsmith.api_url),
                setting(contract.flagsmith.environment_key),
                args.flag,
                samples=args.samples,
                expected=_parse_expect(args.expect),
                tolerance=args.tolerance,
                report_dir=args.report_dir,
            )
            return code
        except (requests.RequestException, OSError, ValueError) as exc:
            print(f"Split audit error: {exc}", file=sys.stderr)
            return 2

    if args.command == "webhook":
        from flagproof_webhook import create_webhook_app

        api_url = setting(contract.flagsmith.api_url)
        admin_token = _optional_setting(contract.flagsmith.admin_token) or os.getenv("FLAGSMITH_ADMIN_TOKEN")
        app = create_webhook_app(
            lambda: execute_contract(
                Path(args.config),
                browser=args.browser,
                intercept=args.intercept,
                report_dir=args.report_dir,
            ),
            report_dir=args.report_dir,
            secret=args.secret,
            auto_revert=args.auto_revert,
            api_url=api_url,
            admin_token=admin_token,
            notify_url=args.notify_url,
        )
        app.run(host=args.host, port=args.port)
        return 0

    return 2


if __name__ == "__main__":
    sys.exit(main())
