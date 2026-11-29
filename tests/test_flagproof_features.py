"""Unit and end-to-end tests covering FlagProof's attribution, diffing, scanning, bootstrap, webhook, split audit, and Playwright intercept/chaos modes."""
from __future__ import annotations

import hashlib
import hmac
import json
import os
import tempfile
import unittest
from contextlib import contextmanager
from pathlib import Path
from threading import Thread
from unittest.mock import patch

import yaml
from flask import Flask, jsonify, request
from werkzeug.serving import make_server

from demo_shop import app as shop
from flagproof import Contract, execute_contract, main, run_doctor
from flagproof_bootstrap import bootstrap_flagsmith
from flagproof_engine import attribute_flag, diff_environments, evaluate_rule_tree
from flagproof_reports import write_reports
from flagproof_scanner import compute_coverage, export_sarif, scan_codebase, scan_codebase_locations, scaffold_contract
from flagproof_webhook import create_webhook_app, send_chat_notification, verify_signature


@contextmanager
def serve(app):
    server = make_server("127.0.0.1", 0, app, threaded=True)
    thread = Thread(target=server.serve_forever)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}"
    finally:
        server.shutdown()
        thread.join()
        server.server_close()


class EngineAndScannerUnitTests(unittest.TestCase):
    def test_rule_tree_and_attribution_priority(self):
        doc = {
            "feature_states": [
                {"feature": {"name": "checkout_v2"}, "enabled": False, "feature_state_value": None}
            ],
            "segments": [
                {
                    "id": 10,
                    "name": "Checkout preview",
                    "rules": [
                        {
                            "type": "ALL",
                            "conditions": [{"property_": "country", "operator": "EQUAL", "value": "IN"}],
                            "rules": [
                                {
                                    "type": "ANY",
                                    "conditions": [
                                        {"property_": "plan", "operator": "IN", "value": "pro,enterprise"},
                                        {"property_": "visits", "operator": "GREATER_THAN", "value": "3"},
                                    ],
                                }
                            ],
                        }
                    ],
                    "feature_states": [
                        {
                            "feature": {"name": "checkout_v2"},
                            "enabled": True,
                            "feature_state_value": "express",
                            "feature_segment": {"priority": 1},
                        }
                    ],
                },
                {
                    "id": 11,
                    "name": "Blocked cohort",
                    "rules": [{"type": "ALL", "conditions": [{"property_": "blocked", "operator": "IS_SET", "value": ""}]}],
                    "feature_states": [
                        {
                            "feature": {"name": "checkout_v2"},
                            "enabled": False,
                            "feature_state_value": None,
                            "feature_segment": {"priority": 0},
                        }
                    ],
                },
            ],
            "identity_overrides": [
                {
                    "identifier": "vip_override",
                    "identity_features": [{"feature": {"name": "checkout_v2"}, "enabled": True, "feature_state_value": "vip"}],
                }
            ],
        }
        # Identity override takes highest precedence
        self.assertIn("Identity override", attribute_flag(doc, "checkout_v2", "vip_override", {"blocked": "yes"}))
        # Lower priority number (0) beats priority 1
        reason_blocked = attribute_flag(doc, "checkout_v2", "u1", {"country": "IN", "visits": 5, "blocked": "1"})
        self.assertIn("Blocked cohort", reason_blocked)
        self.assertIn("enabled=False", reason_blocked)
        # Segment rule match
        reason_preview = attribute_flag(doc, "checkout_v2", "u2", {"country": "IN", "visits": 5})
        self.assertIn("Checkout preview", reason_preview)
        self.assertIn("enabled=True", reason_preview)
        # Fallback to environment default
        self.assertIn("Environment default", attribute_flag(doc, "checkout_v2", "u3", {"country": "US"}))

        # PERCENTAGE_SPLIT rule tree coverage
        matched, _ = evaluate_rule_tree(
            {"type": "ALL", "conditions": [{"property_": "id", "operator": "PERCENTAGE_SPLIT", "value": "100"}]},
            "user_1",
            {},
            seg_id=99,
        )
        self.assertTrue(matched)

    def test_diff_environments_and_scanner_and_reports(self):
        cases = Contract.model_validate(yaml.safe_load(Path("flagproof.yaml").read_text())).tests
        staging = {
            "beta-shopper": {"checkout_v2": {"enabled": True, "value": "v2"}},
            "regular-shopper": {"checkout_v2": {"enabled": False, "value": None}},
            "anonymous-visitor": {"checkout_v2": {"enabled": False, "value": None}},
        }
        prod = {
            "beta-shopper": {"checkout_v2": {"enabled": False, "value": None}},
            "regular-shopper": {"checkout_v2": {"enabled": True, "value": None}},
            "anonymous-visitor": {"checkout_v2": {"enabled": False, "value": None}},
        }
        drift = diff_environments(cases, staging, prod, "staging", "production")
        statuses = {d["persona"]: d["status"] for d in drift}
        self.assertEqual(statuses["beta-shopper"], "DRIFT")
        self.assertEqual(statuses["regular-shopper"], "DRIFT")
        self.assertEqual(statuses["anonymous-visitor"], "SYNCED")

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "app.py").write_text('flagsmith.has_feature("checkout_v2")\nflagsmith.get_feature_value("promo_banner")\n')
            locs = scan_codebase_locations(root)
            self.assertEqual(locs["checkout_v2"][0]["line"], 1)
            self.assertEqual(locs["promo_banner"][0]["line"], 2)
            scanned = scan_codebase(root)
            self.assertIn("checkout_v2", scanned)
            self.assertIn("promo_banner", scanned)
            cov = compute_coverage(scanned, cases)
            self.assertEqual(cov["uncovered"], ["promo_banner"])
            self.assertEqual(cov["coverage_pct"], 50.0)

            summary_file = root / "gh_summary.md"
            report_dir = root / "rep"
            report_dir.mkdir()
            (report_dir / "shot.png").write_bytes(b"\x89PNG\r\n\x1a\n")
            rows = [
                {
                    "persona": "regular-shopper",
                    "check": "checkout_v2",
                    "status": "ROLLOUT LEAK",
                    "detail": "expected=False actual=True",
                    "attribution": "Segment 'Checkout preview' matched",
                    "evidence": ["shot.png", "trace.zip"],
                }
            ]
            sarif_file = export_sarif(rows, locs, report_dir / "results.sarif")
            sarif = json.loads(sarif_file.read_text(encoding="utf-8"))
            self.assertEqual(sarif["runs"][0]["results"][0]["locations"][0]["physicalLocation"]["region"]["startLine"], 1)

            with patch.dict(os.environ, GITHUB_STEP_SUMMARY=str(summary_file)):
                write_reports(
                    report_dir,
                    "demo-shop",
                    rows,
                    coverage=cov,
                    drift_rows=drift,
                    previews=[{"persona": "regular-shopper", "mode": "browser", "status": "FAIL", "image": "shot.png"}],
                    split_report={"flag": "checkout_layout", "samples": 200, "deterministic": True, "status": "PASS", "distribution": {"compact": {"count": 100, "pct": 50.0, "expected": 50.0}}},
                )
            html = (report_dir / "index.html").read_text(encoding="utf-8")
            self.assertIn("Segment &#x27;Checkout preview&#x27; matched", html)
            self.assertIn("Visual Persona Gallery", html)
            self.assertIn("openLightbox", html)
            self.assertIn("Copy trace cmd", html)
            self.assertIn("split-bar", html)
            self.assertIn("Environment Drift Matrix", html)
            self.assertIn("Codebase Flag Coverage", html)
            self.assertIn("Multivariate Split Audit", html)
            self.assertIn("FlagProof Rollout Report", summary_file.read_text(encoding="utf-8"))

    def test_webhook_hmac_signature(self):
        body = b'{"event_type":"FLAG_UPDATED"}'
        sig = hmac.new(b"top-secret", body, hashlib.sha256).hexdigest()
        self.assertTrue(verify_signature(body, sig, "top-secret"))
        self.assertTrue(verify_signature(body, f"sha256={sig}", "top-secret"))
        self.assertFalse(verify_signature(body, "deadbeef", "top-secret"))
        self.assertFalse(verify_signature(body, None, "top-secret"))


class LiveIntegrationTests(unittest.TestCase):
    def _make_flagsmith_mock(self):
        mock = Flask("flagsmith-mock")
        state = {
            "rule": "country",
            "dev_enabled": False,
            "prod_enabled": False,
            "reverted_patches": [],
            "skewed": False,
            "webhooks": [],
            "notifications": [],
        }

        @mock.post("/slack-hook")
        def slack_hook():
            state["notifications"].append(request.json)
            return jsonify(ok=True)

        @mock.get("/health")
        def health():
            return jsonify(status="ok")

        @mock.post("/api/v1/auth/login/")
        def login():
            return jsonify(key="tok-admin")

        @mock.get("/api/v1/organisations/")
        def orgs():
            return jsonify(results=[{"id": 1, "name": "FlagProof Demo Org"}])

        @mock.get("/api/v1/projects/")
        def projects():
            return jsonify([{"id": 7, "name": "demo-shop"}])

        @mock.get("/api/v1/environments/")
        def envs():
            return jsonify(
                results=[
                    {"id": 1, "name": "Development", "api_key": "env-dev"},
                    {"id": 2, "name": "Staging", "api_key": "env-staging"},
                    {"id": 3, "name": "Production", "api_key": "env-prod"},
                ]
            )

        @mock.get("/api/v1/projects/<int:pid>/features/")
        def features(pid):
            return jsonify(results=[])

        @mock.post("/api/v1/projects/<int:pid>/features/")
        def create_feature(pid):
            name = request.json["name"]
            fid = {"checkout_v2": 101, "shipping_banner": 102, "checkout_layout": 103}.get(name, 199)
            return jsonify(id=fid, name=name)

        @mock.get("/api/v1/projects/<int:pid>/segments/")
        def segments(pid):
            return jsonify(results=[])

        @mock.post("/api/v1/projects/<int:pid>/segments/")
        def create_segment(pid):
            return jsonify(id=55, name=request.json["name"], rules=request.json["rules"])

        @mock.get("/api/v1/features/feature-segments/")
        def feature_segments():
            return jsonify(results=[])

        @mock.post("/api/v1/features/feature-segments/")
        def create_feature_segment():
            return jsonify(id=77, **request.json)

        @mock.get("/api/v1/environments/<env_key>/featurestates/")
        def env_featurestates(env_key):
            return jsonify(results=[{"id": 500, "feature": 101, "feature_segment": None}, {"id": 501, "feature": 101, "feature_segment": 77}])

        @mock.patch("/api/v1/environments/<env_key>/featurestates/<int:fs_id>/")
        def patch_featurestate(env_key, fs_id):
            state["reverted_patches"].append((env_key, fs_id, request.json))
            if fs_id == 501 and request.json.get("enabled") is False:
                state["rule"] = "user_type"
            return jsonify(id=fs_id, **request.json)

        @mock.get("/api/v1/environments/<env_key>/api-keys/")
        def api_keys(env_key):
            return jsonify(results=[{"key": "ser.demo"}])

        @mock.get("/api/v1/environments/<env_key>/webhooks/")
        def get_webhooks(env_key):
            return jsonify(results=state["webhooks"])

        @mock.post("/api/v1/environments/<env_key>/webhooks/")
        def create_webhook(env_key):
            state["webhooks"].append(request.json)
            return jsonify(id=1, **request.json)

        @mock.get("/api/v1/flags/")
        def sdk_flags():
            return jsonify(
                [
                    {"feature": {"name": "checkout_v2"}, "enabled": False, "feature_state_value": None},
                    {"feature": {"name": "shipping_banner"}, "enabled": True, "feature_state_value": "Free express shipping over $35"},
                    {"feature": {"name": "checkout_layout"}, "enabled": True, "feature_state_value": "compact"},
                ]
            )

        @mock.post("/api/v1/identities/")
        def sdk_identities():
            key = request.headers.get("X-Environment-Key")
            ident = request.json.get("identifier", "")
            traits = {t["trait_key"]: t["trait_value"] for t in request.json.get("traits", [])}
            if key == "env-prod":
                v2_enabled = state["prod_enabled"]
            else:
                target = {"country": "IN", "user_type": "beta"}[state["rule"]]
                v2_enabled = traits.get(state["rule"]) == target
            if state["skewed"]:
                layout = "compact"
            else:
                digest = int(hashlib.md5(ident.encode()).hexdigest(), 16) % 2
                layout = "compact" if digest == 0 else "stepped"
            return jsonify(
                flags=[
                    {"feature": {"name": "checkout_v2"}, "enabled": v2_enabled, "feature_state_value": None},
                    {"feature": {"name": "shipping_banner"}, "enabled": True, "feature_state_value": "Free express shipping over $35"},
                    {"feature": {"name": "checkout_layout"}, "enabled": True, "feature_state_value": layout},
                ]
            )

        @mock.get("/api/v1/environment-document/")
        def env_doc():
            prop = state["rule"]
            val = "IN" if prop == "country" else "beta"
            return jsonify(
                {
                    "api_key": "ser.demo",
                    "feature_states": [{"feature": {"name": "checkout_v2"}, "enabled": False, "feature_state_value": None}],
                    "segments": [
                        {
                            "id": 55,
                            "name": "Checkout preview",
                            "rules": [{"type": "ALL", "conditions": [{"property_": prop, "operator": "EQUAL", "value": val}]}],
                            "feature_states": [
                                {"feature": {"name": "checkout_v2"}, "enabled": True, "feature_state_value": None, "feature_segment": {"priority": 0}}
                            ],
                        }
                    ],
                }
            )

        return mock, state

    def test_bootstrap_attribution_diff_init_split_webhook_and_browser_modes(self):
        mock, state = self._make_flagsmith_mock()
        with tempfile.TemporaryDirectory() as tmp, serve(mock) as api_url, serve(shop) as shop_url:
            tmp_path = Path(tmp)
            env_file = tmp_path / ".env.flagproof"

            # 1. One-command bootstrap
            info = bootstrap_flagsmith(
                api_url,
                leak_mode=True,
                seed_drift=True,
                webhook_url="http://localhost:8090/webhook",
                wait_seconds=5,
                env_file=env_file,
            )
            self.assertEqual(info["FLAGSMITH_ENVIRONMENT_KEY"], "env-dev")
            self.assertEqual(info["FLAGSMITH_SERVER_KEY"], "ser.demo")
            self.assertTrue(env_file.is_file())
            self.assertEqual(len(state["webhooks"]), 1)

            # 2. Scaffold contract (init)
            scaffold = scaffold_contract(
                project_name="demo-shop",
                api_url=api_url,
                environment_key="env-dev",
                server_key="ser.demo",
                base_url=shop_url,
                root=Path("."),
            )
            self.assertGreaterEqual(len(scaffold["tests"]), 2)

            # 3. Value expectations, root-cause attribution, drift diff, AND Playwright --intercept + --chaos
            adv = yaml.safe_load(Path("flagproof.advanced.yaml").read_text())
            adv["project"]["base_url"] = shop_url
            adv_cfg = tmp_path / "adv.yaml"
            adv_cfg.write_text(yaml.safe_dump(adv))

            env_patch = {
                "FLAGSMITH_API_URL": api_url,
                "FLAGSMITH_ENVIRONMENT_KEY": "env-dev",
                "FLAGSMITH_STAGING_KEY": "env-staging",
                "FLAGSMITH_PROD_KEY": "env-prod",
                "FLAGSMITH_SERVER_KEY": "ser.demo",
                "FLAGSMITH_ADMIN_TOKEN": "tok-admin",
            }
            with patch.dict(os.environ, env_patch):
                # 2b. Doctor diagnostic command
                doc_code, doc_checks = run_doctor(adv_cfg)
                self.assertEqual(doc_code, 0)
                self.assertTrue(any(c["name"] == "flagsmith" and c["status"] == "PASS" for c in doc_checks))

                # Leak active -> fails with root-cause attribution + drift
                res = execute_contract(
                    adv_cfg,
                    browser=True,
                    intercept=True,
                    chaos=True,
                    compare_env="staging:production",
                    fail_on_drift=True,
                    report_dir=tmp_path / "reports",
                )
                self.assertEqual(res["exit_code"], 1)
                self.assertTrue((Path(res["report_folder"]) / "results.sarif").is_file())
                results_json = json.loads((Path(res["report_folder"]) / "results.json").read_text(encoding="utf-8"))
                self.assertGreaterEqual(len(results_json["previews"]), 4)
                leak_rows = [r for r in res["rows"] if r["status"] == "ROLLOUT LEAK"]
                self.assertEqual(len(leak_rows), 1)
                self.assertIn("Checkout preview", leak_rows[0]["attribution"])
                self.assertIn("country EQUAL 'IN'", leak_rows[0]["attribution"])
                # Chaos checks survived 503 outage in real Chromium
                chaos_rows = [r for r in res["rows"] if r["check"].startswith("chaos:")]
                self.assertTrue(chaos_rows and all(r["status"] == "PASS" for r in chaos_rows))

                # 4. Live Webhook + Auto-Revert + Slack notification + Manual Trigger
                hook_app = create_webhook_app(
                    lambda: execute_contract(adv_cfg, report_dir=tmp_path / "hook-reports"),
                    report_dir=tmp_path / "hook-reports",
                    secret="hook-secret",
                    auto_revert=True,
                    api_url=api_url,
                    admin_token="tok-admin",
                    notify_url=f"{api_url}/slack-hook",
                )
                hook_client = hook_app.test_client()
                payload = json.dumps(
                    {
                        "event_type": "FLAG_UPDATED",
                        "data": {
                            "changed_by": "dev@flagproof.local",
                            "new_state": {"id": 501, "enabled": True, "environment": {"id": 1, "name": "Development", "api_key": "env-dev"}, "feature": {"name": "checkout_v2"}},
                            "previous_state": {"id": 501, "enabled": False, "environment": {"id": 1, "name": "Development", "api_key": "env-dev"}, "feature": {"name": "checkout_v2"}},
                        },
                    }
                ).encode("utf-8")
                sig = hmac.new(b"hook-secret", payload, hashlib.sha256).hexdigest()
                hook_resp = hook_client.post("/webhook", data=payload, headers={"X-Flagsmith-Signature": sig}, content_type="application/json")
                self.assertEqual(hook_resp.status_code, 200)
                hook_json = hook_resp.get_json()
                self.assertEqual(hook_json["verdict"], "BLOCKED")
                self.assertTrue(hook_json["reverted"])
                self.assertTrue(hook_json["notified"])
                self.assertEqual(len(state["notifications"]), 1)
                self.assertTrue(send_chat_notification(f"{api_url}/slack-hook", hook_json))
                dash_html = hook_client.get("/").get_data(as_text=True)
                self.assertIn("setInterval(loadEvents, 2000)", dash_html)
                trig_resp = hook_client.post("/api/trigger")
                self.assertEqual(trig_resp.status_code, 200)
                self.assertEqual(len(hook_client.get("/api/events").get_json()), 2)

                # After auto-revert switched rule to user_type, re-running --browser --intercept --chaos passes!
                state["prod_enabled"] = False
                res_ok = execute_contract(
                    adv_cfg,
                    browser=True,
                    intercept=True,
                    chaos=True,
                    report_dir=tmp_path / "reports-ok",
                )
                self.assertEqual(res_ok["exit_code"], 0)

                # 5. Multivariate split audit
                self.assertEqual(main(["audit-split", "checkout_layout", "--config", str(adv_cfg), "--samples", "60", "--expect", "compact=50,stepped=50", "--tolerance", "20"]), 0)
                state["skewed"] = True
                self.assertEqual(main(["audit-split", "checkout_layout", "--config", str(adv_cfg), "--samples", "40", "--expect", "compact=50,stepped=50", "--tolerance", "10"]), 1)
