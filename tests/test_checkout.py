"""Exercise both rollout outcomes using the real shop and an in-process Flagsmith API fixture."""
import json
import os
import tempfile
import unittest
import xml.etree.ElementTree as ET
from contextlib import contextmanager
from pathlib import Path
from threading import Thread
from unittest.mock import patch
from zipfile import ZipFile

import yaml
from flask import Flask, jsonify, request
from werkzeug.serving import make_server

from demo_shop import app as shop
from flagproof import main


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


class CheckoutTest(unittest.TestCase):
    def test_leak_then_fix(self):
        fixture = Flask("fixture")
        rule = "country"

        def flags(enabled):
            return [{"feature": {"name": "checkout_v2"}, "enabled": enabled}]

        @fixture.get("/api/v1/flags/")
        def anonymous():
            return jsonify(flags(False))

        @fixture.post("/api/v1/identities/")
        def identified():
            traits = {t["trait_key"]: t["trait_value"] for t in request.json["traits"]}
            return jsonify(flags=flags(traits[rule] == {"country": "IN", "user_type": "beta"}[rule]))

        with tempfile.TemporaryDirectory() as temp, serve(fixture) as api_url, serve(shop) as shop_url:
            contract = yaml.safe_load(Path("flagproof.yaml").read_text())
            contract["project"]["base_url"] = shop_url
            config = Path(temp) / "contract.yaml"
            config.write_text(yaml.safe_dump(contract))
            with patch.dict(os.environ, FLAGSMITH_API_URL=api_url, FLAGSMITH_ENVIRONMENT_KEY="test-key"):
                for rule, expected_code in [("country", 1), ("user_type", 0)]:
                    root = Path(temp) / rule
                    self.assertEqual(main(["run", "--config", str(config), "--browser", "--report-dir", str(root)]), expected_code)
                    folder, = root.iterdir()
                    rows = json.loads((folder / "results.json").read_text())["checks"]
                    self.assertEqual(len(rows), 7)
                    suite = ET.parse(folder / "junit.xml").getroot()
                    self.assertEqual(suite.get("failures"), "3" if expected_code else "0")
                    self.assertEqual(suite.get("errors"), "0")
                    self.assertTrue((folder / "index.html").is_file())
                    if expected_code:
                        leak, = [row for row in rows if row["status"] == "ROLLOUT LEAK"]
                        self.assertEqual(leak["persona"], "regular-shopper")
                        for row in rows:
                            if row["status"] == "FAIL":
                                png, trace = [folder / path for path in row["evidence"]]
                                self.assertTrue(png.read_bytes().startswith(b"\x89PNG"))
                                with ZipFile(trace) as archive:
                                    self.assertTrue(archive.namelist())
