"""
Diagnostic script — attempts ONE spend directly against Algorand and prints
the FULL, real error message, instead of the generic "Rejected" label the
dashboard shows. Run this in a separate terminal (not the one running the
server) after loading your .env.

Usage:
    cd agent-spend-policy-engine
    python3 test_spend.py
"""

import os
import sys
from dotenv import load_dotenv
from algosdk.v2client import algod
from algosdk import mnemonic, account
from algosdk.transaction import (
    ApplicationNoOpTxn,
    PaymentTxn,
    assign_group_id,
    wait_for_confirmation,
)

load_dotenv()

ALGOD_ADDRESS = os.environ.get("ALGOD_ADDRESS", "https://testnet-api.algonode.cloud")
ALGOD_TOKEN = os.environ.get("ALGOD_TOKEN", "")
POLICY_APP_ID = int(os.environ["POLICY_APP_ID"])
AGENT_MNEMONIC = os.environ["AGENT_MNEMONIC"]
VENDOR_ADDRESS = os.environ["VENDOR_ADDRESS"]

client = algod.AlgodClient(ALGOD_TOKEN, ALGOD_ADDRESS)

private_key = mnemonic.to_private_key(AGENT_MNEMONIC)
agent_address = account.address_from_private_key(private_key)
print(f"Agent address: {agent_address}")
print(f"Policy App ID: {POLICY_APP_ID}")
print(f"Vendor address: {VENDOR_ADDRESS}")

info = client.account_info(agent_address)
print(f"Balance: {info['amount'] / 1_000_000} ALGO")
opted_in = any(a["id"] == POLICY_APP_ID for a in info.get("apps-local-state", []))
print(f"Opted in: {opted_in}")

amount = 2_000_000  # 2 ALGO -- well within the 5 ALGO per-tx cap
print(f"\nAttempting a {amount/1_000_000} ALGO spend...\n")

params = client.suggested_params()

app_call_txn = ApplicationNoOpTxn(
    sender=agent_address, sp=params, index=POLICY_APP_ID,
    app_args=["spend", "data_api"],
)
payment_txn = PaymentTxn(
    sender=agent_address, sp=params, receiver=VENDOR_ADDRESS, amt=amount,
)
group_id = assign_group_id([app_call_txn, payment_txn])
app_call_txn.group = group_id
payment_txn.group = group_id

signed_group = [app_call_txn.sign(private_key), payment_txn.sign(private_key)]

try:
    txid = client.send_transactions(signed_group)
    print(f"Submitted. txid={txid}")
    confirmed = wait_for_confirmation(client, txid, 6)
    print(f"CONFIRMED at round {confirmed.get('confirmed-round')}")
    print(f"Explorer: https://lora.algokit.io/testnet/transaction/{txid}")
except Exception as e:
    print("REJECTED. Full error below:\n")
    print(repr(e))
