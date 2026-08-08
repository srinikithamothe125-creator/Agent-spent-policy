"""
Agent x402 Client
==================

Simulates an autonomous AI agent that:
    1. Requests a paid resource.
    2. Receives HTTP 402 with Algorand payment requirements.
    3. Builds a 2-txn ATOMIC GROUP:
         [0] Policy App call: "spend" -> triggers on-chain policy check
         [1] Payment txn to the vendor for the exact required amount
    4. Signs both txns with the agent's key, encodes them, retries
       the request with X-PAYMENT header.
    5. Prints the result: either the resource + on-chain receipt,
       or a policy rejection.

Setup:
    pip install py-algorand-sdk requests python-dotenv

Environment variables required:
    ALGOD_ADDRESS, ALGOD_TOKEN   (same as server/deploy)
    AGENT_MNEMONIC               25-word mnemonic of the agent's account
                                  (must have opted into POLICY_APP_ID first)
    POLICY_APP_ID

Run:
    python agent_client.py
"""

import os
import sys
import json
import base64
import argparse
import requests
from dotenv import load_dotenv
from algosdk.v2client import algod
from algosdk import mnemonic, account, encoding
from algosdk.transaction import (
    ApplicationNoOpTxn,
    PaymentTxn,
    assign_group_id,
)

load_dotenv()

ALGOD_ADDRESS = os.environ.get("ALGOD_ADDRESS", "https://testnet-api.algonode.cloud")
ALGOD_TOKEN = os.environ.get("ALGOD_TOKEN", "")

for required in ("POLICY_APP_ID", "AGENT_MNEMONIC"):
    if required not in os.environ:
        sys.exit(f"ERROR: {required} is not set. Set it in .env or export it.")

POLICY_APP_ID = int(os.environ["POLICY_APP_ID"])
AGENT_MNEMONIC = os.environ["AGENT_MNEMONIC"]
RESOURCE_URL = os.environ.get("RESOURCE_URL", "http://localhost:4021/resource/market-data")

algod_client = algod.AlgodClient(ALGOD_TOKEN, ALGOD_ADDRESS)


def opt_in_if_needed(agent_address, private_key):
    """Agent must opt in to the policy app once before it can spend."""
    info = algod_client.account_info(agent_address)
    already_opted_in = any(a["id"] == POLICY_APP_ID for a in info.get("apps-local-state", []))
    if already_opted_in:
        return
    print("Opting agent into the Policy App...")
    params = algod_client.suggested_params()
    from algosdk.transaction import ApplicationOptInTxn
    txn = ApplicationOptInTxn(sender=agent_address, sp=params, index=POLICY_APP_ID)
    signed = txn.sign(private_key)
    txid = algod_client.send_transaction(signed)
    from algosdk.transaction import wait_for_confirmation
    wait_for_confirmation(algod_client, txid, 4)
    print("Opt-in confirmed.")


def build_and_sign_payment_group(agent_address, private_key, pay_to, amount, category="data_api"):
    params = algod_client.suggested_params()

    app_call_txn = ApplicationNoOpTxn(
        sender=agent_address,
        sp=params,
        index=POLICY_APP_ID,
        app_args=["spend", category],
    )

    payment_txn = PaymentTxn(
        sender=agent_address,
        sp=params,
        receiver=pay_to,
        amt=amount,
    )

    group_id = assign_group_id([app_call_txn, payment_txn])
    app_call_txn.group = group_id
    payment_txn.group = group_id

    signed_app_call = app_call_txn.sign(private_key)
    signed_payment = payment_txn.sign(private_key)

    return [signed_app_call, signed_payment]


def encode_payment_header(signed_txns):
    """Package the signed group into the X-PAYMENT header format
    expected by x402_server.py: base64(json([msgpack_encode(txn), ...]))."""
    encoded_list = [encoding.msgpack_encode(t) for t in signed_txns]
    raw_json = json.dumps(encoded_list).encode("utf-8")
    return base64.b64encode(raw_json).decode("utf-8")


def parse_args():
    parser = argparse.ArgumentParser(
        description="Simulate an AI agent making an x402-gated, policy-checked spend."
    )
    parser.add_argument(
        "--amount",
        type=int,
        default=None,
        help="Override the spend amount in microAlgos (e.g. --amount 9000000). "
             "Use a value ABOVE your deployed per_tx_cap to deliberately trigger "
             "an on-chain policy rejection for the demo.",
    )
    parser.add_argument(
        "--category",
        default="data_api",
        help="Spend category tag recorded in the app call (default: data_api).",
    )
    return parser.parse_args()


def main():
    args = parse_args()

    private_key = mnemonic.to_private_key(AGENT_MNEMONIC)
    agent_address = account.address_from_private_key(private_key)
    print(f"Agent address: {agent_address}")

    opt_in_if_needed(agent_address, private_key)

    # --- Step 1: initial request, no payment ---
    print(f"Requesting resource: {RESOURCE_URL}")
    resp = requests.get(RESOURCE_URL)

    if resp.status_code == 402:
        print("Received 402 Payment Required:")
        requirements = resp.json()
        print(json.dumps(requirements, indent=2))

        pay_to = requirements["payTo"]
        amount = args.amount if args.amount is not None else requirements["amount"]
        if args.amount is not None:
            print(f"NOTE: overriding amount to {amount} microAlgos via --amount")

        # --- Step 2: build the atomic group and sign ---
        signed_group = build_and_sign_payment_group(
            agent_address, private_key, pay_to, amount, category=args.category
        )
        payment_header = encode_payment_header(signed_group)

        # --- Step 3: retry with payment ---
        print("Retrying request with X-PAYMENT header (atomic group)...")
        resp2 = requests.get(RESOURCE_URL, headers={"X-PAYMENT": payment_header})

        if resp2.status_code == 200:
            print("SUCCESS - resource served, policy approved on-chain:")
            print(json.dumps(resp2.json(), indent=2))
        else:
            print(f"REJECTED (status {resp2.status_code}) - policy engine blocked this spend:")
            print(json.dumps(resp2.json(), indent=2))
    else:
        print(f"Unexpected initial status: {resp.status_code}, body: {resp.text}")


if __name__ == "__main__":
    main()
