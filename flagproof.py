import argparse
import os
import re
import sys
from datetime import datetime, timezone
from tempfile import mkdtemp

from flagproof_reports import record, write_reports
from pathlib import Path
from typing import Annotated, Literal
from urllib.parse import urlsplit

import requests
import yaml
from pydantic import BaseModel, ConfigDict, Field, StringConstraints, ValidationError, model_validator


Name = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]


class Schema(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class Project(Schema):
    name: Name
    base_url: Name | None = None


class Connection(Schema):
    api_url: Name
    environment_key: Name


class Assertion(Schema):
    selector: Name
    state: Literal["visible", "hidden"]


class Browser(Schema):
    path: Name
    assertions: list[Assertion] = Field(min_length=1)


class Case(Schema):
    name: Name
    identity: Name | None
    traits: dict[Name, str | bool | int | float] = Field(default_factory=dict)
    flags: dict[Name, bool] = Field(min_length=1)
    browser: Browser | None = None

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


def setting(value):
    ref = re.fullmatch(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}", value)
    if ref:
        value = os.getenv(ref[1])
        if not value:
            raise ValueError(f"set environment variable {ref[1]}")
    return value


def evaluate(base, key, case):
    headers = {"X-Environment-Key": key}
    options = dict(headers=headers, timeout=10, allow_redirects=False)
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
        result = {}
        for flag in flags:
            name, enabled = flag["feature"]["name"], flag["enabled"]
            if not isinstance(name, str) or type(enabled) is not bool or name in result:
                raise TypeError
            result[name] = enabled
        return result
    except (ValueError, KeyError, TypeError) as exc:
        raise ValueError("unexpected Flagsmith response") from exc


def main(argv=None):
    parser = argparse.ArgumentParser(description="Check persona rollout expectations against Flagsmith")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("validate").add_argument("config", nargs="?", default="flagproof.yaml")
    run = commands.add_parser("run")
    run.add_argument("--browser", action="store_true", help="Verify browser assertions and save evidence")
    run.add_argument("--report-dir", type=Path, help="Parent directory for per-run HTML, JSON and JUnit reports")
    run.add_argument("--config", default="flagproof.yaml")
    args = parser.parse_args(argv)
    try:
        contract = Contract.model_validate(yaml.safe_load(Path(args.config).read_text(encoding="utf-8-sig")))
        if args.command == "validate":
            print(f"Valid contract: {len(contract.tests)} cases")
            return 0
        base = setting(contract.flagsmith.api_url).rstrip("/")
        url = urlsplit(base)
        if url.scheme not in {"http", "https"} or not url.hostname or url.username or url.query or url.fragment:
            raise ValueError("api_url must be an HTTP(S) base URL")
        if not base.endswith("/api/v1"):
            base += "/api/v1"
        key = setting(contract.flagsmith.environment_key)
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

    rows = []
    folder = None
    browser_cases = [case for case in contract.tests if case.browser]
    try:
        if args.browser or args.report_dir:
            root = args.report_dir or Path("flagproof-reports")
            root.mkdir(parents=True, exist_ok=True)
            prefix = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ-")
            folder = Path(mkdtemp(dir=root, prefix=prefix))
        for case in contract.tests:
            try:
                flags = evaluate(base, key, case)
            except (requests.RequestException, ValueError) as exc:
                detail = type(exc).__name__ if isinstance(exc, requests.RequestException) else str(exc)
                record(rows, case.name, "Flagsmith", "ERROR", detail)
                continue
            for name, expected in case.flags.items():
                actual = flags.get(name)
                status = "PASS"
                if actual != expected:
                    status = "ROLLOUT LEAK" if actual is True else "FAIL"
                detail = f"expected={expected} actual={actual if actual is not None else 'missing'}"
                record(rows, case.name, name, status, detail)
        if args.browser:
            from flagproof_browser import run_browser
            if not browser_cases:
                record(rows, "runner", "browser", "ERROR", "No browser assertions in contract")
            else:
                app_url = setting(contract.project.base_url or "")
                app = urlsplit(app_url)
                if app.scheme not in {"http", "https"} or not app.hostname or app.username is not None or app.query or app.fragment:
                    raise ValueError("project.base_url must be an HTTP(S) base URL for browser checks")
                run_browser(browser_cases, app_url, folder, rows)
    except (OSError, ValueError) as exc:
        record(rows, "runner", "configuration", "ERROR", str(exc))
    if folder:
        try:
            write_reports(folder, contract.project.name, rows)
        except OSError as exc:
            print(f"Cannot write reports: {exc}", file=sys.stderr)
            return 2
    if any(row["status"] == "ERROR" for row in rows):
        return 2
    return int(any(row["status"] != "PASS" for row in rows))


if __name__ == "__main__":
    sys.exit(main())
