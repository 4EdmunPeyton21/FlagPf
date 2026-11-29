"""Live Flagsmith webhook guardrail server with auto-polling UI, manual revert, and Slack/Discord alerts."""
from __future__ import annotations

import hashlib
import hmac
import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

import requests
from flask import Flask, abort, jsonify, request, send_from_directory

from flagproof_bootstrap import FlagsmithAdminClient


def verify_signature(body: bytes, signature: str | None, secret: str) -> bool:
    """Verify Flagsmith X-Flagsmith-Signature HMAC-SHA256 header."""
    if not signature:
        return False
    expected = hmac.new(secret.encode("utf-8"), body, hashlib.sha256).hexdigest()
    provided = signature.removeprefix("sha256=").strip()
    return hmac.compare_digest(expected, provided)


def send_chat_notification(notify_url: str, event: dict[str, Any]) -> bool:
    """Forward a concise leak/block alert to a Slack or Discord incoming webhook."""
    leaks = [c for c in event.get("checks", []) if c.get("status") != "PASS"]
    reasons = "; ".join(
        f"{c['persona']} -> {c['check']} ({c.get('attribution') or c['detail']})"
        for c in leaks[:3]
    )
    msg = (
        f"[FlagProof {event['verdict']}] `{event['feature']}` in `{event['environment']}` "
        f"changed by `{event['changed_by']}`"
        + (" | AUTO-REVERTED" if event.get("reverted") else "")
        + (f"\nDetails: {reasons}" if reasons else "")
    )
    body = {"content": msg} if "discord" in notify_url.lower() else {"text": msg}
    try:
        resp = requests.post(notify_url, json=body, timeout=5)
        return resp.ok
    except requests.RequestException:
        return False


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
    notify_url: str | None = None,
) -> Flask:
    """Create the Flask app that turns Flagsmith webhooks into a live auto-refreshing rollout gate."""
    app = Flask(__name__)
    resolved_reports = report_dir.resolve()
    resolved_reports.mkdir(parents=True, exist_ok=True)
    events: list[dict[str, Any]] = []
    app.config["EVENTS"] = events

    def _record_event(
        *,
        event_type: str,
        feature_name: str,
        env_name: str,
        changed_by: str,
        new_state: dict[str, Any],
        previous_state: dict[str, Any],
        allow_auto_revert: bool,
    ) -> dict[str, Any]:
        result = run_verification()
        exit_code = int(result["exit_code"])
        reverted = False
        revert_detail = ""
        if allow_auto_revert and exit_code == 1 and auto_revert and previous_state and api_url and admin_token:
            try:
                reverted, revert_detail = _revert_feature_state(api_url, admin_token, new_state, previous_state)
            except ValueError as exc:
                revert_detail = f"Auto-revert failed: {exc}"

        report_folder = result.get("report_folder")
        report_base = ""
        report_link = ""
        if report_folder:
            try:
                rel = Path(report_folder).resolve().relative_to(resolved_reports).as_posix()
                report_base = f"/reports/{rel}"
                report_link = f"{report_base}/index.html"
            except ValueError:
                pass

        event = {
            "id": len(events) + 1,
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "event_type": event_type,
            "feature": feature_name,
            "environment": env_name,
            "changed_by": changed_by,
            "verdict": "PASSED" if exit_code == 0 else ("BLOCKED" if exit_code == 1 else "ERROR"),
            "exit_code": exit_code,
            "reverted": reverted,
            "revert_detail": revert_detail,
            "can_revert": bool(not reverted and previous_state and api_url and admin_token),
            "new_state": new_state,
            "previous_state": previous_state,
            "report_base": report_base,
            "report_url": report_link,
            "checks": result.get("rows", []),
        }
        events.insert(0, event)
        del events[50:]
        (resolved_reports / "webhook-events.json").write_text(json.dumps(events, indent=2), encoding="utf-8")
        if notify_url and exit_code != 0:
            event["notified"] = send_chat_notification(notify_url, event)
        return event

    @app.get("/health")
    def health():
        return jsonify(status="ok", events=len(events), auto_revert=auto_revert)

    @app.get("/api/events")
    def list_events():
        return jsonify(events)

    @app.post("/api/trigger")
    def trigger_now():
        event = _record_event(
            event_type="MANUAL_TRIGGER",
            feature_name="manual-check",
            env_name="configured",
            changed_by="dashboard-user",
            new_state={},
            previous_state={},
            allow_auto_revert=False,
        )
        return jsonify(event), 200

    @app.post("/api/revert/<int:event_id>")
    def manual_revert(event_id: int):
        target = next((ev for ev in events if ev.get("id") == event_id), None)
        if not target:
            abort(404, "Event not found")
        if not (target.get("previous_state") and api_url and admin_token):
            return jsonify(error="Rollback metadata or admin credentials unavailable"), 400
        try:
            ok, detail = _revert_feature_state(api_url, admin_token, target.get("new_state") or {}, target["previous_state"])
        except ValueError as exc:
            return jsonify(error=str(exc)), 500
        target["reverted"] = ok
        target["can_revert"] = False
        target["revert_detail"] = detail
        (resolved_reports / "webhook-events.json").write_text(json.dumps(events, indent=2), encoding="utf-8")
        return jsonify(target), 200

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

        event = _record_event(
            event_type=payload.get("event_type", "FLAG_UPDATED"),
            feature_name=feature_name,
            env_name=env_name,
            changed_by=changed_by,
            new_state=new_state,
            previous_state=previous_state,
            allow_auto_revert=True,
        )
        return jsonify(event), 200

    @app.get("/")
    def dashboard():
        return f"""<!doctype html><html lang="en"><meta charset="utf-8"><title>FlagProof Live Guardrail</title>
<style>
:root{{--bg:#f6f5f0;--card:#fffdf8;--ink:#1b2e26;--muted:#5b6d64;--line:#d5ddd5;--ok:#157347;--leak:#b45309;--err:#6d28d9}}
*{{box-sizing:border-box}}body{{margin:0;padding:28px 20px;background:var(--bg);color:var(--ink);font:15px/1.5 system-ui,-apple-system,sans-serif}}
.wrap{{max-width:940px;margin:0 auto}}.head{{display:flex;justify-content:space-between;align-items:center;gap:12px;flex-wrap:wrap;margin-bottom:18px}}
.pulse{{display:inline-flex;align-items:center;gap:8px;font-size:13px;color:var(--muted)}}
.dot{{width:9px;height:9px;border-radius:50%;background:var(--ok);box-shadow:0 0 0 4px rgba(21,115,71,.2)}}
.btn{{background:var(--ink);color:#fff;border:0;border-radius:8px;padding:8px 14px;font:inherit;font-size:13px;cursor:pointer}}
.btn.alt{{background:var(--card);color:var(--ink);border:1px solid var(--line)}}.btn.warn{{background:var(--leak)}}
.toolbar{{display:flex;gap:8px;flex-wrap:wrap;margin-bottom:16px}}
.card{{background:var(--card);border:1px solid var(--line);border-radius:12px;padding:16px 18px;margin-bottom:12px}}
.card-top{{display:flex;justify-content:space-between;align-items:center;gap:10px;flex-wrap:wrap}}
.badge{{color:#fff;padding:2px 10px;border-radius:999px;font-size:12px;font-weight:700}}
.PASSED{{background:var(--ok)}}.BLOCKED{{background:var(--leak)}}.ERROR{{background:var(--err)}}
.fail-list{{margin:10px 0 0;padding-left:18px;font-size:13px}}
.thumbs{{display:flex;gap:10px;flex-wrap:wrap;margin-top:10px}}.thumbs img{{width:180px;border:1px solid var(--line);border-radius:6px}}
code{{background:#eef2ec;padding:1px 5px;border-radius:4px;font-size:13px}}
</style>
<div class="wrap">
  <div class="head">
    <div><h1 style="margin:0 0 4px">FlagProof Live Guardrail</h1>
    <div class="pulse"><span class="dot"></span>Guardrail Armed · Listening on <code>POST /webhook</code> · Auto-revert: <strong>{'ENABLED' if auto_revert else 'disabled'}</strong></div></div>
    <button type="button" class="btn" id="trigger-btn" onclick="triggerRun()">Verify Now</button>
  </div>
  <div class="toolbar">
    <button type="button" class="btn alt" onclick="setFilter('ALL')">All</button>
    <button type="button" class="btn alt" onclick="setFilter('BLOCKED')">Blocked / Leaks</button>
    <button type="button" class="btn alt" onclick="setFilter('PASSED')">Passed</button>
  </div>
  <div id="feed">Loading events…</div>
</div>
<script>
let filterMode='ALL';
const esc=(s)=>String(s??'').replace(/[&<>"']/g,(c)=>({{'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}}[c]));
function setFilter(m){{filterMode=m;loadEvents();}}
async function triggerRun(){{
  const b=document.getElementById('trigger-btn'); b.disabled=true; b.textContent='Running…';
  try{{ await fetch('/api/trigger',{{method:'POST'}}); await loadEvents(); }} finally {{ b.disabled=false; b.textContent='Verify Now'; }}
}}
async function revertEvent(id){{
  await fetch(`/api/revert/${{id}}`,{{method:'POST'}}); await loadEvents();
}}
async function loadEvents(){{
  const res=await fetch('/api/events'); const list=await res.json();
  const shown=list.filter((e)=>filterMode==='ALL'||e.verdict===filterMode);
  const feed=document.getElementById('feed');
  if(!shown.length){{feed.innerHTML='<div class="card">Waiting for Flagsmith <code>FLAG_UPDATED</code> webhook events or click <strong>Verify Now</strong>.</div>';return;}}
  feed.innerHTML=shown.map((ev)=>{{
    const fails=(ev.checks||[]).filter((c)=>c.status!=='PASS');
    const imgs=[...new Set(fails.flatMap((c)=>(c.evidence||[]).filter((p)=>p.endsWith('.png'))))];
    const revHtml=ev.reverted?` · <strong>AUTO-REVERTED</strong> (${{esc(ev.revert_detail)}})`:(ev.revert_detail?` · ${{esc(ev.revert_detail)}}`:'');
    const failHtml=fails.length?`<ul class="fail-list">${{fails.map((f)=>`<li><code>${{esc(f.persona)}}</code> · <code>${{esc(f.check)}}</code>: ${{esc(f.detail)}} ${{f.attribution?`<em>(${{esc(f.attribution)}})</em>`:''}}</li>`).join('')}}</ul>`:'';
    const imgHtml=imgs.length&&ev.report_base?`<div class="thumbs">${{imgs.map((p)=>`<a href="${{esc(ev.report_base)}}/${{esc(p)}}"><img src="${{esc(ev.report_base)}}/${{esc(p)}}" alt="Evidence"></a>`).join('')}}</div>`:'';
    const revBtn=ev.can_revert?`<button type="button" class="btn warn" onclick="revertEvent(${{ev.id}})">Revert Flag</button>`:'';
    const repLink=ev.report_url?`<a href="${{esc(ev.report_url)}}">Open proof report</a>`:'';
    return `<article class="card"><div class="card-top"><strong>${{esc(ev.feature)}} · ${{esc(ev.environment)}}</strong>
      <span class="badge ${{esc(ev.verdict)}}">${{esc(ev.verdict)}}</span></div>
      <p style="margin:6px 0">Changed by <code>${{esc(ev.changed_by)}}</code> at ${{esc(ev.timestamp)}}${{revHtml}}</p>
      ${{failHtml}}${{imgHtml}}<div style="display:flex;gap:12px;align-items:center;margin-top:10px">${{repLink}}${{revBtn}}</div></article>`;
  }}).join('');
}}
loadEvents(); setInterval(loadEvents, 2000);
</script></html>"""

    return app
