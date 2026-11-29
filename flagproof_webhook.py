"""Live Flagsmith webhook guardrail server with evidence feed and optional auto-revert."""
from __future__ import annotations

import hashlib
import hmac
import json
from datetime import datetime, timezone
from html import escape
from pathlib import Path
from typing import Any, Callable

from flask import Flask, abort, jsonify, request, send_from_directory

from flagproof_bootstrap import FlagsmithAdminClient


def verify_signature(body: bytes, signature: str | None, secret: str) -> bool:
    """Verify Flagsmith X-Flagsmith-Signature HMAC-SHA256 header."""
    if not signature:
        return False
    expected = hmac.new(secret.encode("utf-8"), body, hashlib.sha256).hexdigest()
    provided = signature.removeprefix("sha256=").strip()
    return hmac.compare_digest(expected, provided)


def _revert_feature_state(
    api_url: str,
    admin_token: str,
    new_state: dict[str, Any],
    previous_state: dict[str, Any],
) -> tuple[bool, str]:
    """Restore previous feature state via the Flagsmith Management API."""
    state_id = previous_state.get("id") or new_state.get("id")
    env = previous_state.get("environment") or new_state.get("environment") or {}
    env_key = env.get("api_key")
    env_id = env.get("id")
    client = FlagsmithAdminClient(api_url, token=admin_token)
    if not env_key and env_id is not None:
        env_info = client.request("GET", f"/environments/{env_id}/")
        env_key = (env_info or {}).get("api_key")
    if not env_key or state_id is None:
        return False, "Missing environment api_key or feature_state id in webhook payload"
    body: dict[str, Any] = {"enabled": bool(previous_state.get("enabled", False))}
    if "value" in previous_state:
        body["feature_state_value"] = previous_state["value"]
    client.request("PATCH", f"/environments/{env_key}/featurestates/{state_id}/", body)
    return True, f"Reverted state #{state_id} in env '{env.get('name', env_key)}' to enabled={body['enabled']}"


def create_webhook_app(
    run_verification: Callable[[], dict[str, Any]],
    *,
    report_dir: Path = Path("flagproof-reports"),
    secret: str | None = None,
    auto_revert: bool = False,
    api_url: str | None = None,
    admin_token: str | None = None,
) -> Flask:
    """Create the Flask app that turns Flagsmith FLAG_UPDATED webhooks into automated rollout gates."""
    app = Flask(__name__)
    resolved_reports = report_dir.resolve()
    resolved_reports.mkdir(parents=True, exist_ok=True)
    events: list[dict[str, Any]] = []
    app.config["EVENTS"] = events

    @app.get("/health")
    def health():
        return jsonify(status="ok", events=len(events), auto_revert=auto_revert)

    @app.get("/api/events")
    def list_events():
        return jsonify(events)

    @app.get("/reports/<path:subpath>")
    def serve_report(subpath: str):
        target = (resolved_reports / subpath).resolve()
        if resolved_reports not in target.parents or not target.is_file():
            abort(404)
        return send_from_directory(resolved_reports, subpath)

    @app.post("/webhook")
    def handle_webhook():
        raw = request.get_data()
        if secret and not verify_signature(raw, request.headers.get("X-Flagsmith-Signature"), secret):
            abort(401, "Invalid webhook signature")
        payload = request.get_json(silent=True)
        if not isinstance(payload, dict):
            abort(400, "Invalid JSON webhook payload")

        data = payload.get("data") or {}
        new_state = data.get("new_state") or {}
        previous_state = data.get("previous_state") or {}
        feature_name = ((new_state.get("feature") or previous_state.get("feature")) or {}).get("name", "unknown")
        env_name = ((new_state.get("environment") or previous_state.get("environment")) or {}).get("name", "unknown")
        changed_by = data.get("changed_by", "unknown")

        result = run_verification()
        exit_code = int(result["exit_code"])
        reverted = False
        revert_detail = ""
        if exit_code == 1 and auto_revert and previous_state and api_url and admin_token:
            try:
                reverted, revert_detail = _revert_feature_state(api_url, admin_token, new_state, previous_state)
            except ValueError as exc:
                revert_detail = f"Auto-revert failed: {exc}"

        report_folder = result.get("report_folder")
        report_link = ""
        if report_folder:
            try:
                rel = Path(report_folder).resolve().relative_to(resolved_reports).as_posix()
                report_link = f"/reports/{rel}/index.html"
            except ValueError:
                report_link = ""

        event = {
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "event_type": payload.get("event_type", "FLAG_UPDATED"),
            "feature": feature_name,
            "environment": env_name,
            "changed_by": changed_by,
            "verdict": "PASSED" if exit_code == 0 else ("BLOCKED" if exit_code == 1 else "ERROR"),
            "exit_code": exit_code,
            "reverted": reverted,
            "revert_detail": revert_detail,
            "report_url": report_link,
            "checks": result.get("rows", []),
        }
        events.insert(0, event)
        del events[50:]
        (resolved_reports / "webhook-events.json").write_text(json.dumps(events, indent=2), encoding="utf-8")
        return jsonify(event), 200

    @app.get("/")
    def dashboard():
        cards = []
        for ev in events:
            verdict = ev["verdict"]
            color = "#157347" if verdict == "PASSED" else ("#b45309" if verdict == "BLOCKED" else "#6d28d9")
            rev = f' · <strong>AUTO-REVERTED</strong> ({escape(ev["revert_detail"])})' if ev["reverted"] else (
                f' · {escape(ev["revert_detail"])}' if ev["revert_detail"] else ""
            )
            link = f'<a href="{escape(ev["report_url"])}">Open proof report</a>' if ev["report_url"] else ""
            cards.append(
                f'<article style="border:1px solid #d5ddd5;border-radius:10px;padding:16px;margin-bottom:12px;background:#fffdf8">'
                f'<div style="display:flex;justify-content:space-between;gap:12px;flex-wrap:wrap">'
                f'<strong>{escape(ev["feature"])} · {escape(ev["environment"])}</strong>'
                f'<span style="background:{color};color:#fff;padding:2px 10px;border-radius:999px;font-size:12px;font-weight:700">{escape(verdict)}</span></div>'
                f'<p style="margin:8px 0 4px">Changed by <code>{escape(ev["changed_by"])}</code> at {escape(ev["timestamp"])}{rev}</p>'
                f'{link}</article>'
            )
        body = "".join(cards) or "<p>Waiting for Flagsmith <code>FLAG_UPDATED</code> webhook events on <code>POST /webhook</code>…</p>"
        return (
            "<!doctype html><html lang='en'><meta charset='utf-8'><title>FlagProof Live Guardrail</title>"
            "<body style='font:15px/1.5 system-ui;margin:32px auto;max-width:900px;padding:0 20px;background:#f6f5f0;color:#1b2e26'>"
            "<h1>FlagProof Live Webhook Guardrail</h1>"
            f"<p>Auto-revert: <strong>{'ENABLED' if auto_revert else 'disabled'}</strong> · Events recorded: <strong>{len(events)}</strong></p>"
            f"{body}</body></html>"
        )

    return app
