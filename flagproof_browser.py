"""Playwright verification with zero-code-change Flagsmith interception and chaos outage checks."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from flagproof_reports import record


def target_url(base: str, path: str, persona: str, query_param: str | None = "persona") -> str:
    """Resolve a local contract path onto base, optionally injecting the persona query parameter."""
    parts = urlsplit(path)
    if parts.scheme or parts.netloc or not path.startswith("/") or "\\" in path or path.startswith("//"):
        raise ValueError("browser.path must be a local path starting with /")
    query = parse_qsl(parts.query, keep_blank_values=True)
    if query_param:
        query = [(k, v) for k, v in query if k != query_param]
        query.append((query_param, persona))
    return base.rstrip("/") + urlunsplit(("", "", parts.path, urlencode(query), parts.fragment))


def _flagsmith_sdk_list(evaluated_flags: dict[str, dict[str, Any]]) -> list[dict[str, Any]]:
    return [
        {
            "feature": {"name": name, "type": "STANDARD"},
            "enabled": bool(state["enabled"]),
            "feature_state_value": state.get("value"),
        }
        for name, state in evaluated_flags.items()
    ]


def _install_flag_interceptor(context: Any, evaluated_flags: dict[str, dict[str, Any]]) -> None:
    """Intercept browser calls to Flagsmith SDK endpoints and serve evaluated persona state."""
    flag_list = _flagsmith_sdk_list(evaluated_flags)
    cors_headers = {
        "Access-Control-Allow-Origin": "*",
        "Access-Control-Allow-Headers": "X-Environment-Key, Content-Type",
        "Access-Control-Allow-Methods": "GET, POST, OPTIONS",
    }

    def handle(route: Any) -> None:
        req = route.request
        if req.method == "OPTIONS":
            route.fulfill(status=204, headers=cors_headers)
            return
        path = urlsplit(req.url).path.rstrip("/")
        if path.endswith("/api/v1/flags"):
            route.fulfill(
                status=200,
                content_type="application/json",
                headers=cors_headers,
                body=json.dumps(flag_list),
            )
            return
        if path.endswith("/api/v1/identities"):
            route.fulfill(
                status=200,
                content_type="application/json",
                headers=cors_headers,
                body=json.dumps({"flags": flag_list, "traits": []}),
            )
            return
        route.continue_()

    context.route("**/api/v1/**", handle)


def _install_chaos_interceptor(context: Any) -> None:
    """Force Flagsmith browser SDK endpoints to fail with HTTP 503."""

    def handle(route: Any) -> None:
        path = urlsplit(route.request.url).path.rstrip("/")
        if path.endswith(("/api/v1/flags", "/api/v1/identities", "/api/v1/environment-document")):
            route.fulfill(
                status=503,
                content_type="application/json",
                headers={"Access-Control-Allow-Origin": "*"},
                body=json.dumps({"detail": "FlagProof chaos outage injected"}),
            )
            return
        route.continue_()

    context.route("**/api/v1/**", handle)


def _configure_persona_context(context: Any, base: str, browser_cfg: Any, evaluated_flags: dict[str, dict[str, Any]] | None, intercept: bool) -> None:
    if getattr(browser_cfg, "headers", None):
        context.set_extra_http_headers(browser_cfg.headers)
    if getattr(browser_cfg, "cookies", None):
        origin = urlsplit(base)
        cookies = []
        for item in browser_cfg.cookies:
            cookie = dict(item)
            cookie.setdefault("url", f"{origin.scheme}://{origin.netloc}")
            cookies.append(cookie)
        context.add_cookies(cookies)
    if getattr(browser_cfg, "local_storage", None):
        payload = json.dumps(browser_cfg.local_storage)
        context.add_init_script(
            f"const __fp = {payload}; for (const [k, v] of Object.entries(__fp)) localStorage.setItem(k, String(v));"
        )
    if (intercept or getattr(browser_cfg, "intercept", False)) and evaluated_flags is not None:
        _install_flag_interceptor(context, evaluated_flags)


def _capture_evidence(
    page: Any,
    context: Any,
    folder: Path,
    prefix: str,
    failed: list[dict[str, Any]],
    *,
    persona: str,
    mode: str,
    previews: list[dict[str, str]] | None = None,
) -> None:
    screenshot = f"{prefix}.png"
    trace = f"{prefix}.zip"
    captured_png = False
    try:
        page.screenshot(path=folder / screenshot, timeout=5000)
        captured_png = True
        for row in failed:
            row["evidence"].append(screenshot)
    except Exception:
        pass
    finally:
        if failed:
            context.tracing.stop(path=folder / trace)
            for row in failed:
                row["evidence"].append(trace)
        else:
            context.tracing.stop()
    if previews is not None and captured_png:
        previews.append({"persona": persona, "mode": mode, "status": "FAIL" if failed else "PASS", "image": screenshot})


def check_page(
    browser: Any,
    case: Any,
    url: str,
    folder: Path,
    index: int,
    rows: list[dict[str, Any]],
    *,
    base: str,
    evaluated_flags: dict[str, dict[str, Any]] | None = None,
    intercept: bool = False,
    previews: list[dict[str, str]] | None = None,
) -> None:
    """Open a persona's target page in an isolated Chromium context and verify selector states."""
    from playwright.sync_api import Error, TimeoutError

    start = len(rows)
    prefix = f"case-{index}"
    with browser.new_context() as context:
        _configure_persona_context(context, base, case.browser, evaluated_flags, intercept)
        context.tracing.start(screenshots=True, snapshots=True)
        page = context.new_page()
        try:
            response = page.goto(url, wait_until="domcontentloaded", timeout=15000)
            if response is None or not response.ok:
                raise ValueError(f"Navigation returned {response.status if response else 'no HTTP response'}")
            for assertion in case.browser.assertions:
                label = f"{assertion.selector} {assertion.state}"
                try:
                    page.locator(assertion.selector).wait_for(state=assertion.state, timeout=3000)
                    record(rows, case.name, label, "PASS", "Matched expected state")
                except TimeoutError:
                    record(rows, case.name, label, "FAIL", "Expected state did not appear within 3 seconds")
        except (Error, ValueError) as exc:
            record(rows, case.name, "browser", "ERROR", str(exc))
        _capture_evidence(
            page,
            context,
            folder,
            prefix,
            [r for r in rows[start:] if r["status"] != "PASS"],
            persona=case.name,
            mode="browser",
            previews=previews,
        )


def check_chaos(
    browser: Any,
    case: Any,
    url: str,
    folder: Path,
    index: int,
    rows: list[dict[str, Any]],
    *,
    previews: list[dict[str, str]] | None = None,
) -> None:
    """Verify the target route degrades gracefully when Flagsmith returns HTTP 503."""
    from playwright.sync_api import Error, TimeoutError

    start = len(rows)
    prefix = f"chaos-{index}"
    page_errors: list[str] = []
    with browser.new_context() as context:
        _install_chaos_interceptor(context)
        context.tracing.start(screenshots=True, snapshots=True)
        page = context.new_page()
        page.on("pageerror", lambda err: page_errors.append(str(err)))
        try:
            response = page.goto(url, wait_until="domcontentloaded", timeout=15000)
            if response is None or response.status >= 500:
                status = response.status if response else "no HTTP response"
                record(rows, case.name, "chaos:fallback", "FAIL", f"App crashed with HTTP {status} during Flagsmith 503 outage")
            else:
                chaos_cfg = getattr(case, "chaos", None)
                assertions = getattr(chaos_cfg, "assertions", None) or []
                for assertion in assertions:
                    label = f"chaos:{assertion.selector} {assertion.state}"
                    try:
                        page.locator(assertion.selector).wait_for(state=assertion.state, timeout=3000)
                        record(rows, case.name, label, "PASS", "Fallback matched expected state during 503 outage")
                    except TimeoutError:
                        record(rows, case.name, label, "FAIL", "Fallback element missing during Flagsmith 503 outage")
                if page_errors:
                    record(rows, case.name, "chaos:js-errors", "FAIL", f"Uncaught page errors: {'; '.join(page_errors)}")
                elif not assertions:
                    record(rows, case.name, "chaos:fallback", "PASS", f"Survived Flagsmith 503 outage cleanly (HTTP {response.status})")
        except Error as exc:
            record(rows, case.name, "chaos:browser", "ERROR", str(exc))
        _capture_evidence(
            page,
            context,
            folder,
            prefix,
            [r for r in rows[start:] if r["status"] != "PASS"],
            persona=case.name,
            mode="chaos",
            previews=previews,
        )


def run_browser(
    cases: list[Any],
    base: str,
    folder: Path,
    rows: list[dict[str, Any]],
    *,
    evaluated_by_case: dict[str, dict[str, dict[str, Any]]] | None = None,
    intercept: bool = False,
    chaos: bool = False,
    previews: list[dict[str, str]] | None = None,
) -> None:
    """Execute browser contract checks (and optional chaos outage checks) across all browser cases."""
    try:
        from playwright.sync_api import Error, sync_playwright
    except ImportError:
        record(rows, "runner", "browser", "ERROR", "Install FlagProof with the browser extra")
        return
    try:
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch()
            for index, case in enumerate(cases, 1):
                try:
                    use_intercept = intercept or getattr(case.browser, "intercept", False)
                    fields_set = getattr(case.browser, "model_fields_set", set())
                    if use_intercept and "persona_query_param" not in fields_set:
                        qparam = None
                    else:
                        qparam = getattr(case.browser, "persona_query_param", "persona")
                    url = target_url(base, case.browser.path, case.name, query_param=qparam)
                    flags = (evaluated_by_case or {}).get(case.name)
                    check_page(
                        browser,
                        case,
                        url,
                        folder,
                        index,
                        rows,
                        base=base,
                        evaluated_flags=flags,
                        intercept=use_intercept,
                        previews=previews,
                    )
                    if chaos or getattr(case, "chaos", None) is not None:
                        chaos_path = getattr(getattr(case, "chaos", None), "path", None) or case.browser.path
                        chaos_url = target_url(base, chaos_path, case.name, query_param=None if use_intercept else qparam)
                        check_chaos(browser, case, chaos_url, folder, index, rows, previews=previews)
                except (Error, OSError, ValueError) as exc:
                    record(rows, case.name, "browser", "ERROR", str(exc))
            browser.close()
    except Error as exc:
        record(rows, "runner", "browser", "ERROR", str(exc))
