"""Bootstrap a self-hosted Flagsmith instance with demo projects, flags, segments, and webhooks."""
from __future__ import annotations

import time
from pathlib import Path
from typing import Any

import requests

from flagproof_engine import auth_headers, normalize_api_base


DEFAULT_EMAIL = "admin@flagproof.local"
DEFAULT_PASSWORD = "flagproof-dev-password"
DEFAULT_ORG = "FlagProof Demo Org"
DEFAULT_PROJECT = "demo-shop"


class FlagsmithAdminClient:
    """Thin wrapper around Flagsmith's REST Management API for bootstrapping and rollbacks."""

    def __init__(self, api_url: str, token: str | None = None):
        self.base = normalize_api_base(api_url)
        self.token = token

    def request(self, method: str, path: str, payload: dict[str, Any] | None = None, auth: bool = True) -> Any:
        headers = {"Content-Type": "application/json"}
        if auth and self.token:
            headers.update(auth_headers(self.token))
        url = f"{self.base}{path if path.startswith('/') else '/' + path}"
        resp = requests.request(method, url, json=payload, headers=headers, timeout=15)
        if not resp.ok:
            raise ValueError(f"{method} {path} returned HTTP {resp.status_code}: {resp.text[:300]}")
        if resp.status_code == 204 or not resp.text:
            return None
        return resp.json()

    def wait_until_ready(self, timeout_seconds: int = 60) -> None:
        root = self.base.removesuffix("/api/v1")
        deadline = time.monotonic() + timeout_seconds
        while time.monotonic() < deadline:
            try:
                resp = requests.get(f"{root}/health", timeout=3)
                if resp.status_code < 500:
                    return
            except requests.RequestException:
                pass
            time.sleep(1.5)
        raise TimeoutError(f"Flagsmith at {root} did not become ready within {timeout_seconds}s")

    def ensure_login(self, email: str, password: str) -> str:
        try:
            res = self.request("POST", "/auth/login/", {"email": email, "password": password}, auth=False)
        except ValueError:
            res = self.request(
                "POST",
                "/auth/users/",
                {
                    "email": email,
                    "password": password,
                    "re_password": password,
                    "first_name": "FlagProof",
                    "last_name": "Admin",
                },
                auth=False,
            )
        token = (res or {}).get("key") or (res or {}).get("auth_token")
        if not token:
            raise ValueError("Flagsmith login/signup did not return an auth token")
        self.token = token
        return token


def _results(payload: Any) -> list[dict[str, Any]]:
    if isinstance(payload, list):
        return payload
    if isinstance(payload, dict) and isinstance(payload.get("results"), list):
        return payload["results"]
    return []


def _ensure_org(client: FlagsmithAdminClient, name: str) -> dict[str, Any]:
    orgs = _results(client.request("GET", "/organisations/"))
    return next((o for o in orgs if o.get("name") == name), None) or (orgs[0] if orgs else client.request("POST", "/organisations/", {"name": name}))


def _ensure_project(client: FlagsmithAdminClient, org_id: int, name: str) -> dict[str, Any]:
    projects = _results(client.request("GET", "/projects/"))
    match = next((p for p in projects if p.get("name") == name), None)
    return match or client.request("POST", "/projects/", {"name": name, "organisation": org_id})


def _ensure_environments(client: FlagsmithAdminClient, project_id: int, names: list[str]) -> dict[str, dict[str, Any]]:
    existing = _results(client.request("GET", f"/environments/?project={project_id}"))
    by_name = {env["name"]: env for env in existing}
    result: dict[str, dict[str, Any]] = {}
    for name in names:
        env = by_name.get(name) or client.request("POST", "/environments/", {"name": name, "project": project_id})
        result[name] = env
    return result


def _ensure_feature(
    client: FlagsmithAdminClient,
    project_id: int,
    name: str,
    *,
    default_enabled: bool = False,
    initial_value: Any = None,
    multivariate_options: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    features = _results(client.request("GET", f"/projects/{project_id}/features/"))
    match = next((f for f in features if f.get("name") == name), None)
    if match:
        return match
    payload: dict[str, Any] = {"name": name, "default_enabled": default_enabled}
    if initial_value is not None:
        payload["initial_value"] = initial_value
    if multivariate_options:
        payload["type"] = "MULTIVARIATE"
        payload["multivariate_options"] = multivariate_options
    return client.request("POST", f"/projects/{project_id}/features/", payload)


def _set_env_feature_state(
    client: FlagsmithAdminClient,
    env_key: str,
    feature_id: int,
    *,
    enabled: bool,
    value: Any = None,
    feature_segment_id: int | None = None,
) -> dict[str, Any] | None:
    states = _results(client.request("GET", f"/environments/{env_key}/featurestates/?feature={feature_id}"))
    target = next(
        (fs for fs in states if fs.get("feature_segment") == feature_segment_id),
        states[0] if (states and feature_segment_id is None) else None,
    )
    body: dict[str, Any] = {"enabled": enabled}
    if value is not None:
        body["feature_state_value"] = value
    if target:
        return client.request("PATCH", f"/environments/{env_key}/featurestates/{target['id']}/", body)
    return None


def _ensure_segment(client: FlagsmithAdminClient, project_id: int, name: str, prop: str, value: str) -> dict[str, Any]:
    segments = _results(client.request("GET", f"/projects/{project_id}/segments/"))
    rule = {"type": "ALL", "rules": [], "conditions": [{"property": prop, "operator": "EQUAL", "value": value}]}
    existing = next((s for s in segments if s.get("name") == name), None)
    if existing:
        return client.request("PUT", f"/projects/{project_id}/segments/{existing['id']}/", {"name": name, "project": project_id, "rules": [rule]})
    return client.request("POST", f"/projects/{project_id}/segments/", {"name": name, "project": project_id, "rules": [rule]})


def _ensure_segment_override(
    client: FlagsmithAdminClient,
    env_id: int,
    env_key: str,
    feature_id: int,
    segment_id: int,
    enabled: bool,
) -> None:
    existing = _results(client.request("GET", f"/features/feature-segments/?environment={env_id}&feature={feature_id}"))
    fs_seg = next((item for item in existing if item.get("segment") == segment_id), None)
    if not fs_seg:
        fs_seg = client.request(
            "POST",
            "/features/feature-segments/",
            {"feature": feature_id, "segment": segment_id, "environment": env_id, "priority": 0},
        )
    if fs_seg and fs_seg.get("id") is not None:
        _set_env_feature_state(client, env_key, feature_id, enabled=enabled, feature_segment_id=fs_seg["id"])


def _ensure_server_key(client: FlagsmithAdminClient, env_key: str) -> str | None:
    try:
        keys = _results(client.request("GET", f"/environments/{env_key}/api-keys/"))
        if keys:
            return keys[0].get("key")
        created = client.request("POST", f"/environments/{env_key}/api-keys/", {"name": "flagproof-server"})
        return (created or {}).get("key")
    except ValueError:
        return None


def _ensure_webhook(client: FlagsmithAdminClient, env_key: str, webhook_url: str, secret: str | None = None) -> None:
    try:
        hooks = _results(client.request("GET", f"/environments/{env_key}/webhooks/"))
        if any(h.get("url") == webhook_url for h in hooks):
            return
        payload: dict[str, Any] = {"url": webhook_url, "enabled": True}
        if secret:
            payload["secret"] = secret
        client.request("POST", f"/environments/{env_key}/webhooks/", payload)
    except ValueError:
        pass


def bootstrap_flagsmith(
    api_url: str = "http://localhost:8000",
    *,
    email: str = DEFAULT_EMAIL,
    password: str = DEFAULT_PASSWORD,
    project_name: str = DEFAULT_PROJECT,
    leak_mode: bool = False,
    seed_drift: bool = True,
    webhook_url: str | None = None,
    webhook_secret: str | None = None,
    wait_seconds: int = 45,
    env_file: Path | None = Path(".env.flagproof"),
) -> dict[str, Any]:
    """Seed a self-hosted Flagsmith instance for FlagProof and optionally write .env.flagproof."""
    client = FlagsmithAdminClient(api_url)
    client.wait_until_ready(timeout_seconds=wait_seconds)
    token = client.ensure_login(email, password)
    org = _ensure_org(client, DEFAULT_ORG)
    project = _ensure_project(client, org["id"], project_name)
    envs = _ensure_environments(client, project["id"], ["Development", "Staging", "Production"])

    checkout_v2 = _ensure_feature(client, project["id"], "checkout_v2", default_enabled=False)
    shipping_banner = _ensure_feature(
        client,
        project["id"],
        "shipping_banner",
        default_enabled=True,
        initial_value="Free express shipping over $35",
    )
    try:
        checkout_layout = _ensure_feature(
            client,
            project["id"],
            "checkout_layout",
            default_enabled=True,
            initial_value="compact",
            multivariate_options=[
                {"type": "unicode", "string_value": "compact", "default_percentage_allocation": 50},
                {"type": "unicode", "string_value": "stepped", "default_percentage_allocation": 50},
            ],
        )
    except ValueError:
        checkout_layout = _ensure_feature(
            client,
            project["id"],
            "checkout_layout",
            default_enabled=True,
            initial_value="compact",
        )

    seg_prop, seg_val = ("country", "IN") if leak_mode else ("user_type", "beta")
    segment = _ensure_segment(client, project["id"], "Checkout preview", seg_prop, seg_val)

    dev, staging, prod = envs["Development"], envs["Staging"], envs["Production"]
    for env in (dev, staging):
        _set_env_feature_state(client, env["api_key"], checkout_v2["id"], enabled=False)
        _ensure_segment_override(client, env["id"], env["api_key"], checkout_v2["id"], segment["id"], enabled=True)
        _set_env_feature_state(client, env["api_key"], shipping_banner["id"], enabled=True, value="Free express shipping over $35")
        _set_env_feature_state(client, env["api_key"], checkout_layout["id"], enabled=True)

    # Production intentionally remains off for checkout_v2 when seed_drift=True so `flagproof diff` flags drift.
    _set_env_feature_state(client, prod["api_key"], checkout_v2["id"], enabled=not seed_drift)
    _set_env_feature_state(client, prod["api_key"], shipping_banner["id"], enabled=True, value="Free express shipping over $35")
    _set_env_feature_state(client, prod["api_key"], checkout_layout["id"], enabled=True)

    server_key = _ensure_server_key(client, dev["api_key"])
    if webhook_url:
        _ensure_webhook(client, dev["api_key"], webhook_url, secret=webhook_secret)

    info = {
        "FLAGSMITH_API_URL": api_url.rstrip("/"),
        "FLAGSMITH_ENVIRONMENT_KEY": dev["api_key"],
        "FLAGSMITH_STAGING_KEY": staging["api_key"],
        "FLAGSMITH_PROD_KEY": prod["api_key"],
        "FLAGSMITH_ADMIN_TOKEN": token,
        "FLAGSMITH_PROJECT_ID": str(project["id"]),
        **({"FLAGSMITH_SERVER_KEY": server_key} if server_key else {}),
    }
    if env_file is not None:
        lines = [f"{k}={v}" for k, v in info.items()]
        env_file.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return info
