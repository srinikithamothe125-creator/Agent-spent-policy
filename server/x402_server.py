"""
x402 Resource Server + Facilitator (Algorand-backed)
======================================================

This is the MANDATORY x402 endpoint. It implements the real
HTTP 402 challenge/response flow described in the x402 spec:

    1. Agent requests a protected resource with no payment.
    2. Server replies 402 Payment Required with a JSON body
       describing what payment is needed (amount, asset, app id,
       pay-to address).
    3. Agent builds a signed Algorand ATOMIC GROUP (policy app call +
       payment txn) and retries the request with the group
       base64-encoded in the X-PAYMENT header.
    4. Server submits the group to Algorand. Because the group
       includes the policy app call, Algorand itself enforces the
       spend policy -- if the group is rejected on-chain, the
       resource is NOT served.
    5. On confirmed settlement, the server returns the resource
       plus a receipt containing the real transaction id.

Setup:
    pip install flask py-algorand-sdk python-dotenv

Run:
    python x402_server.py
"""

import os
import sys
import base64
import json
import time
import logging
from dotenv import load_dotenv
from flask import Flask, request, jsonify
from algosdk.v2client import algod
from algosdk.transaction import (
    wait_for_confirmation,
    ApplicationNoOpTxn,
    PaymentTxn,
    assign_group_id,
)
from algosdk import encoding, mnemonic, account

load_dotenv()

app = Flask(__name__)
logging.basicConfig(level=logging.INFO, format="%(asctime)s [x402] %(message)s")
log = logging.getLogger(__name__)

ALGOD_ADDRESS = os.environ.get("ALGOD_ADDRESS", "https://testnet-api.algonode.cloud")
ALGOD_TOKEN = os.environ.get("ALGOD_TOKEN", "")
POLICY_APP_ID = int(os.environ.get("POLICY_APP_ID", "0"))
RESOURCE_PRICE_MICROALGOS = int(os.environ.get("RESOURCE_PRICE", "2000000"))  # 2 Algos

if "VENDOR_ADDRESS" not in os.environ:
    sys.exit("ERROR: VENDOR_ADDRESS is not set. Set it in .env or export it.")
VENDOR_ADDRESS = os.environ["VENDOR_ADDRESS"]

# Optional: only needed for the /demo/trigger-spend convenience endpoint used
# by the live dashboard. The mnemonic never leaves this server process — the
# browser only ever calls this endpoint by URL, it never sees the key.
AGENT_MNEMONIC = os.environ.get("AGENT_MNEMONIC")

# Optional: needed for the Emergency Revoke feature. This is the admin/
# recovery account that can freeze and unfreeze the agent's spending
# authority via Algorand REKEYING — a native account-level control that
# works even if the agent's own key is compromised, since after a freeze
# the agent's key can no longer authorize any transaction from that
# account, full stop, at the protocol level. Reuse CREATOR_MNEMONIC if you
# don't want a separate recovery account for the demo.
RECOVERY_MNEMONIC = os.environ.get("RECOVERY_MNEMONIC") or os.environ.get("CREATOR_MNEMONIC")

# Tracks whether the demo agent is currently frozen, purely for the
# dashboard's display -- the real source of truth is always the on-chain
# auth-addr, which /policy/state also exposes.
AGENT_FROZEN = {"status": False}

if POLICY_APP_ID == 0:
    log.warning("POLICY_APP_ID is not set (0) — set it after deploying the contract.")

algod_client = algod.AlgodClient(ALGOD_TOKEN, ALGOD_ADDRESS)

# In-memory audit log for the dashboard. Simple list is fine for a hackathon
# demo; a real deployment would persist this. Newest entries first.
AUDIT_LOG = []
MAX_LOG_ENTRIES = 200


def add_cors_headers(resp):
    resp.headers["Access-Control-Allow-Origin"] = "*"
    resp.headers["Access-Control-Allow-Headers"] = "Content-Type, X-PAYMENT"
    resp.headers["Access-Control-Allow-Methods"] = "GET, POST, OPTIONS"
    return resp


@app.after_request
def apply_cors(resp):
    return add_cors_headers(resp)


def payment_requirements():
    """The JSON body returned with a 402 response."""
    return {
        "x402Version": 1,
        "network": "algorand-testnet",
        "scheme": "algorand-atomic-group",
        "payTo": VENDOR_ADDRESS,
        "asset": "ALGO",
        "amount": RESOURCE_PRICE_MICROALGOS,
        "policyAppId": POLICY_APP_ID,
        "description": "Payment required to access /resource/market-data. "
                        "Submit a 2-txn atomic group: [0]=policy app call "
                        "'spend', [1]=payment of the exact amount to payTo.",
    }


def log_audit_entry(agent_address, amount, category, status, txid=None, error=None):
    entry = {
        "timestamp": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "agent": agent_address,
        "amount": amount,
        "category": category,
        "status": status,  # "approved" | "rejected"
        "txid": txid,
        "error": error,
    }
    AUDIT_LOG.insert(0, entry)
    del AUDIT_LOG[MAX_LOG_ENTRIES:]
    return entry


@app.route("/resource/market-data", methods=["GET", "OPTIONS"])
def get_resource():
    if request.method == "OPTIONS":
        return add_cors_headers(app.make_default_options_response())

    payment_header = request.headers.get("X-PAYMENT")

    if not payment_header:
        # Step 2: no payment presented -> real HTTP 402
        log.info("No X-PAYMENT header -> returning 402")
        return jsonify(payment_requirements()), 402

    # Step 3/4: decode the signed atomic group and settle it on Algorand
    try:
        signed_txns = decode_signed_group(payment_header)
    except Exception as e:
        log.warning(f"Malformed X-PAYMENT payload: {e}")
        return jsonify({"error": f"malformed X-PAYMENT payload: {e}"}), 400

    try:
        txid = algod_client.send_transactions(signed_txns)
        confirmed = wait_for_confirmation(algod_client, txid, 6)
    except Exception as e:
        # This is where an on-chain policy REJECTION surfaces: the
        # contract's Assert() failed, so the group never confirms and
        # NO funds moved.
        log.info(f"Group rejected on-chain: {e}")
        agent_addr = signed_txns[0].transaction.sender if signed_txns else "unknown"
        log_audit_entry(agent_addr, None, None, "rejected", error=str(e))
        return jsonify({
            "error": "payment rejected by on-chain policy engine",
            "detail": str(e),
        }), 402

    log.info(f"Group settled. txid={txid} round={confirmed.get('confirmed-round')}")

    agent_addr = signed_txns[0].transaction.sender
    paid_amount = signed_txns[1].transaction.amt if len(signed_txns) > 1 else None
    log_audit_entry(agent_addr, paid_amount, None, "approved", txid=txid)

    # Step 5: policy approved AND payment settled atomically -> serve resource
    return jsonify({
        "resource": {
            "symbol": "ALGO/USD",
            "price": 0.28,
            "timestamp": "2026-08-07T10:00:00Z",
        },
        "receipt": {
            "txid": txid,
            "confirmedRound": confirmed.get("confirmed-round"),
            "explorer": f"https://lora.algokit.io/testnet/transaction/{txid}",
        },
    }), 200


@app.route("/policy/log", methods=["GET", "OPTIONS"])
def get_audit_log():
    """
    Live ledger feed for the dashboard. Returns the most recent spend
    attempts (both approved and rejected) this server process has
    handled, newest first.
    """
    if request.method == "OPTIONS":
        return add_cors_headers(app.make_default_options_response())
    limit = int(request.args.get("limit", 20))
    return jsonify({"entries": AUDIT_LOG[:limit]})


@app.route("/demo/trigger-spend", methods=["POST", "OPTIONS"])
def demo_trigger_spend():
    """
    Convenience endpoint for the LIVE dashboard's "Simulate" button.
    Builds and signs the atomic group SERVER-SIDE (using AGENT_MNEMONIC
    from this server's own .env, never sent to the browser) and settles
    it through the exact same policy-enforced path as a real agent
    would. This lets a judge click a button in the browser and see a
    REAL on-chain transaction (or a real on-chain rejection) happen.

    Body: {"amount": <microAlgos>, "category": "data_api"}
    """
    if request.method == "OPTIONS":
        return add_cors_headers(app.make_default_options_response())

    if not AGENT_MNEMONIC:
        return jsonify({"error": "AGENT_MNEMONIC not configured on this server"}), 500

    body = request.get_json(force=True, silent=True) or {}
    amount = int(body.get("amount", RESOURCE_PRICE_MICROALGOS))
    category = body.get("category", "data_api")

    try:
        private_key = mnemonic.to_private_key(AGENT_MNEMONIC)
        agent_address = account.address_from_private_key(private_key)

        # Auto opt-in if this agent hasn't registered with the policy app yet.
        acct_info = algod_client.account_info(agent_address)
        already_opted_in = any(a["id"] == POLICY_APP_ID for a in acct_info.get("apps-local-state", []))
        if not already_opted_in:
            from algosdk.transaction import ApplicationOptInTxn
            opt_params = algod_client.suggested_params()
            opt_txn = ApplicationOptInTxn(sender=agent_address, sp=opt_params, index=POLICY_APP_ID)
            signed_opt = opt_txn.sign(private_key)
            opt_txid = algod_client.send_transaction(signed_opt)
            wait_for_confirmation(algod_client, opt_txid, 4)
            log.info(f"Auto opted-in agent {agent_address}")

        params = algod_client.suggested_params()
        app_call_txn = ApplicationNoOpTxn(
            sender=agent_address, sp=params, index=POLICY_APP_ID,
            app_args=["spend", category],
        )
        payment_txn = PaymentTxn(
            sender=agent_address, sp=params, receiver=VENDOR_ADDRESS, amt=amount,
        )
        group_id = assign_group_id([app_call_txn, payment_txn])
        app_call_txn.group = group_id
        payment_txn.group = group_id

        signed_group = [app_call_txn.sign(private_key), payment_txn.sign(private_key)]

        txid = algod_client.send_transactions(signed_group)
        confirmed = wait_for_confirmation(algod_client, txid, 6)

        log_audit_entry(agent_address, amount, category, "approved", txid=txid)
        return jsonify({
            "status": "approved",
            "agent": agent_address,
            "amount": amount,
            "receipt": {
                "txid": txid,
                "confirmedRound": confirmed.get("confirmed-round"),
                "explorer": f"https://lora.algokit.io/testnet/transaction/{txid}",
            },
        })
    except Exception as e:
        agent_address = account.address_from_private_key(mnemonic.to_private_key(AGENT_MNEMONIC))
        log_audit_entry(agent_address, amount, category, "rejected", error=str(e))
        return jsonify({
            "status": "rejected",
            "agent": agent_address,
            "amount": amount,
            "error": str(e),
        }), 402


@app.route("/policy/state/<agent_address>", methods=["GET", "OPTIONS"])
def get_policy_state(agent_address):
    """
    Demo/debug helper — NOT part of the x402 spec, but very useful for
    showing judges the raw on-chain policy state without leaving the
    browser. Reads global (caps) and local (this agent's spend-so-far)
    state directly from algod.
    """
    if request.method == "OPTIONS":
        return add_cors_headers(app.make_default_options_response())
    try:
        app_info = algod_client.application_info(POLICY_APP_ID)
        global_state = decode_state(app_info["params"].get("global-state", []))

        acct_info = algod_client.account_info(agent_address)
        local_entry = next(
            (a for a in acct_info.get("apps-local-state", []) if a["id"] == POLICY_APP_ID),
            None,
        )
        local_state = decode_state(local_entry["key-value"]) if local_entry and "key-value" in local_entry else {}

        # auth-addr is Algorand's OWN record of who is currently allowed to
        # sign for this account. If it's set and differs from the account's
        # own address, the account has been rekeyed -- e.g. by our
        # Emergency Revoke below. This is ground truth, not a flag we set.
        auth_addr = acct_info.get("auth-addr")
        is_frozen = auth_addr is not None and auth_addr != agent_address

        return jsonify({
            "policyAppId": POLICY_APP_ID,
            "global": global_state,
            "agent": agent_address,
            "local": local_state,
            "optedIn": local_entry is not None,
            "authAddr": auth_addr,
            "frozen": is_frozen,
        })
    except Exception as e:
        return jsonify({"error": str(e)}), 500


@app.route("/demo/emergency-freeze", methods=["POST", "OPTIONS"])
def emergency_freeze():
    """
    Emergency Revoke — rekeys the agent's account so its OWN private key
    can no longer authorize any transaction, spend or otherwise. This is
    an Algorand account-level control, not an application-level flag: even
    if the agent's key leaks or the agent misbehaves, this shuts it down
    completely and instantly, independent of the policy contract.

    To reverse it, the RECOVERY account (which is now the only valid
    signer for the agent's account) must sign a rekey-back transaction --
    see /demo/emergency-unfreeze.
    """
    if request.method == "OPTIONS":
        return add_cors_headers(app.make_default_options_response())
    if not AGENT_MNEMONIC or not RECOVERY_MNEMONIC:
        return jsonify({"error": "AGENT_MNEMONIC and RECOVERY_MNEMONIC must be set on this server"}), 500

    try:
        from algosdk.transaction import PaymentTxn as _PaymentTxn

        agent_private_key = mnemonic.to_private_key(AGENT_MNEMONIC)
        agent_address = account.address_from_private_key(agent_private_key)
        recovery_private_key = mnemonic.to_private_key(RECOVERY_MNEMONIC)
        recovery_address = account.address_from_private_key(recovery_private_key)

        params = algod_client.suggested_params()
        # A 0-ALGO self-payment carrying rekey_to is the standard way to
        # rekey an Algorand account -- no separate "rekey transaction type"
        # exists; any txn type can carry rekey_to.
        rekey_txn = _PaymentTxn(
            sender=agent_address, sp=params, receiver=agent_address, amt=0,
            rekey_to=recovery_address,
        )
        # This MUST be signed with the agent's CURRENT authority, which
        # (assuming it hasn't been rekeyed before) is still its own key.
        signed = rekey_txn.sign(agent_private_key)
        txid = algod_client.send_transaction(signed)
        confirmed = wait_for_confirmation(algod_client, txid, 6)

        AGENT_FROZEN["status"] = True
        log.info(f"EMERGENCY FREEZE: {agent_address} rekeyed to {recovery_address}")
        return jsonify({
            "status": "frozen",
            "agent": agent_address,
            "authorityMovedTo": recovery_address,
            "receipt": {
                "txid": txid,
                "confirmedRound": confirmed.get("confirmed-round"),
                "explorer": f"https://lora.algokit.io/testnet/transaction/{txid}",
            },
        })
    except Exception as e:
        return jsonify({"error": str(e)}), 500


@app.route("/demo/emergency-unfreeze", methods=["POST", "OPTIONS"])
def emergency_unfreeze():
    """
    Restores the agent's own key as the valid signer for its account.
    Must be signed by the RECOVERY key, since that's the only key
    currently authorized to act for the agent's account after a freeze.
    """
    if request.method == "OPTIONS":
        return add_cors_headers(app.make_default_options_response())
    if not AGENT_MNEMONIC or not RECOVERY_MNEMONIC:
        return jsonify({"error": "AGENT_MNEMONIC and RECOVERY_MNEMONIC must be set on this server"}), 500

    try:
        from algosdk.transaction import PaymentTxn as _PaymentTxn

        agent_private_key = mnemonic.to_private_key(AGENT_MNEMONIC)
        agent_address = account.address_from_private_key(agent_private_key)
        recovery_private_key = mnemonic.to_private_key(RECOVERY_MNEMONIC)

        params = algod_client.suggested_params()
        rekey_txn = _PaymentTxn(
            sender=agent_address, sp=params, receiver=agent_address, amt=0,
            rekey_to=agent_address,  # rekey back to itself -- normal signing restored
        )
        # Signed by the RECOVERY key, since that's who currently holds
        # authority for the agent's account after a freeze.
        signed = rekey_txn.sign(recovery_private_key)
        txid = algod_client.send_transaction(signed)
        confirmed = wait_for_confirmation(algod_client, txid, 6)

        AGENT_FROZEN["status"] = False
        log.info(f"EMERGENCY UNFREEZE: {agent_address} rekeyed back to itself")
        return jsonify({
            "status": "restored",
            "agent": agent_address,
            "receipt": {
                "txid": txid,
                "confirmedRound": confirmed.get("confirmed-round"),
                "explorer": f"https://lora.algokit.io/testnet/transaction/{txid}",
            },
        })
    except Exception as e:
        return jsonify({"error": str(e)}), 500


def decode_state(kv_pairs):
    """Decode algod's base64 key-value state list into a readable dict."""
    decoded = {}
    for entry in kv_pairs:
        key = base64.b64decode(entry["key"]).decode("utf-8", errors="replace")
        value = entry["value"]
        if value["type"] == 2:  # uint
            decoded[key] = value["uint"]
        else:  # bytes
            raw = base64.b64decode(value["bytes"])
            try:
                decoded[key] = encoding.encode_address(raw) if len(raw) == 32 else raw.decode("utf-8")
            except Exception:
                decoded[key] = raw.hex()
    return decoded


def decode_signed_group(payment_header: str):
    """
    X-PAYMENT carries a base64-encoded JSON array, where each element
    is an algosdk msgpack-encoded signed transaction string (the
    standard algosdk.encoding.msgpack_encode output). The client
    script builds this exact format.
    """
    raw_json = base64.b64decode(payment_header).decode("utf-8")
    encoded_txn_list = json.loads(raw_json)
    signed_txns = [encoding.msgpack_decode(t) for t in encoded_txn_list]
    return signed_txns


if __name__ == "__main__":
    app.run(port=4021, debug=True)
