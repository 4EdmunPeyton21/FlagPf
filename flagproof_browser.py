"""Playwright checks for apps that accept a persona query parameter."""
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from flagproof_reports import record


def persona_url(base, path, persona):
    parts = urlsplit(path)
    if parts.scheme or parts.netloc or not path.startswith("/") or "\\" in path or path.startswith("//"):
        raise ValueError("browser.path must be a local path starting with /")
    query = [(k, v) for k, v in parse_qsl(parts.query, keep_blank_values=True) if k != "persona"]
    query.append(("persona", persona))
    return base.rstrip("/") + urlunsplit(("", "", parts.path, urlencode(query), parts.fragment))


def check_page(browser, case, url, folder, index, rows):
    from playwright.sync_api import Error, TimeoutError

    start = len(rows)
    prefix = f"case-{index}"
    with browser.new_context() as context:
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
        failed = [row for row in rows[start:] if row["status"] != "PASS"]
        if failed:
            screenshot = prefix + ".png"
            trace = prefix + ".zip"
            try:
                page.screenshot(path=folder / screenshot, timeout=5000)
                for row in failed:
                    row["evidence"].append(screenshot)
            finally:
                context.tracing.stop(path=folder / trace)
                for row in failed:
                    row["evidence"].append(trace)
        else:
            context.tracing.stop()


def run_browser(cases, base, folder, rows):
    try:
        from playwright.sync_api import Error, sync_playwright
    except ImportError:
        record(rows, "runner", "browser", "ERROR", 'Install FlagProof with the browser extra')
        return
    try:
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch()
            for index, case in enumerate(cases, 1):
                try:
                    check_page(browser, case, persona_url(base, case.browser.path, case.name), folder, index, rows)
                except (Error, OSError, ValueError) as exc:
                    record(rows, case.name, "browser", "ERROR", str(exc))
            browser.close()
    except Error as exc:
        record(rows, "runner", "browser", "ERROR", str(exc))
