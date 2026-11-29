"""Local FlagProof checkout demo (SSR + client-side SDK checkout). Run from the project root."""
from pathlib import Path

import requests
import yaml
from flask import Flask, abort, make_response, render_template, request

from flagproof import Contract, evaluate_detailed, setting


app = Flask(__name__)
contract = Contract.model_validate(yaml.safe_load(Path(__file__).with_name("flagproof.yaml").read_text()))
personas = {case.name: case for case in contract.tests}


@app.get("/")
@app.get("/checkout")
def checkout():
    persona = request.args.get("persona", request.cookies.get("persona", "anonymous-visitor"))
    if persona not in personas:
        abort(400, "Unknown demo persona")
    base = setting(contract.flagsmith.api_url).rstrip("/")
    if not base.endswith("/api/v1"):
        base += "/api/v1"
    try:
        flags = evaluate_detailed(base, setting(contract.flagsmith.environment_key), personas[persona])
        express = flags["checkout_v2"]["enabled"]
        banner = flags.get("shipping_banner", {}).get("value") if flags.get("shipping_banner", {}).get("enabled") else None
        layout = flags.get("checkout_layout", {}).get("value") if flags.get("checkout_layout", {}).get("enabled") else "standard"
    except (requests.RequestException, ValueError, KeyError):
        return "Checkout unavailable. Check the Flagsmith connection and checkout_v2 flag.", 503
    response = make_response(
        render_template(
            "checkout.html",
            persona=persona,
            personas=personas,
            express=express,
            banner=banner,
            layout=layout,
            flag_states=flags,
            persona_traits=personas[persona].traits,
            review=request.args.get("step") == "review",
        )
    )
    response.set_cookie("persona", persona, httponly=True, samesite="Lax")
    response.headers["Cache-Control"] = "no-store"
    return response


@app.get("/client-checkout")
def client_checkout():
    """Unmodified client-side Flagsmith checkout route used to showcase --intercept and --chaos."""
    api_url = setting(contract.flagsmith.api_url).rstrip("/")
    if not api_url.endswith("/api/v1"):
        api_url += "/api/v1"
    env_key = setting(contract.flagsmith.environment_key)
    return render_template("client_checkout.html", api_url=api_url, env_key=env_key)


@app.post("/order")
def order():
    return render_template("checkout.html", confirmed=True)


if __name__ == "__main__":
    setting(contract.flagsmith.api_url)
    setting(contract.flagsmith.environment_key)
    app.run(host="127.0.0.1", port=8080)
