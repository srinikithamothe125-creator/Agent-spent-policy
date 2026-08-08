"""
Deploy the Policy App to Algorand TestNet.

Setup:
    pip install pyteal py-algorand-sdk python-dotenv

Environment variables required (put in a .env file or export):
    ALGOD_ADDRESS   e.g. https://testnet-api.algonode.cloud
    ALGOD_TOKEN     usually "" for AlgoNode public endpoint
    CREATOR_MNEMONIC   25-word mnemonic of the account deploying/administering the policy

Run:
    python policy_contract.py   # generates the TEAL files first
    python deploy.py
"""

import os
import sys
import base64
from dotenv import load_dotenv
from algosdk.v2client import algod
from algosdk import account, mnemonic
from algosdk.error import AlgodHTTPError
from algosdk.transaction import (
    ApplicationCreateTxn,
    StateSchema,
    OnComplete,
    wait_for_confirmation,
)

load_dotenv()  # reads a .env file in the current directory if present

ALGOD_ADDRESS = os.environ.get("ALGOD_ADDRESS", "https://testnet-api.algonode.cloud")
ALGOD_TOKEN = os.environ.get("ALGOD_TOKEN", "")

if "CREATOR_MNEMONIC" not in os.environ:
    sys.exit(
        "ERROR: CREATOR_MNEMONIC is not set.\n"
        "Set it in a .env file or with: export CREATOR_MNEMONIC=\"word1 word2 ... word25\""
    )
CREATOR_MNEMONIC = os.environ["CREATOR_MNEMONIC"]

# ---- demo policy values (tune for your pitch) ----
PER_TX_CAP = 5_000_000     # microAlgos, e.g. 5 Algos per transaction
DAILY_CAP = 20_000_000     # microAlgos, e.g. 20 Algos per day
PAYMENT_ASSET_ID = 0        # 0 = native ALGO. Set to an ASA id to use a mock stablecoin.


def compile_teal(client, source_code: str) -> bytes:
    result = client.compile(source_code)
    return base64.b64decode(result["result"])


def main():
    client = algod.AlgodClient(ALGOD_TOKEN, ALGOD_ADDRESS)

    creator_private_key = mnemonic.to_private_key(CREATOR_MNEMONIC)
    creator_address = account.address_from_private_key(creator_private_key)
    print(f"Deploying from creator address: {creator_address}")

    # Fail fast with a clear message if the account has no testnet ALGO yet.
    try:
        info = client.account_info(creator_address)
        balance = info.get("amount", 0)
        print(f"Creator balance: {balance / 1_000_000} ALGO")
        if balance == 0:
            sys.exit(
                "ERROR: Creator account has 0 ALGO on testnet.\n"
                "Fund it first at https://bank.testnet.algorand.network/ "
                f"(address: {creator_address})"
            )
    except AlgodHTTPError as e:
        sys.exit(f"ERROR: could not reach algod at {ALGOD_ADDRESS}: {e}")

    try:
        with open("policy_approval.teal") as f:
            approval_source = f.read()
        with open("policy_clear.teal") as f:
            clear_source = f.read()
    except FileNotFoundError:
        sys.exit(
            "ERROR: policy_approval.teal / policy_clear.teal not found.\n"
            "Run 'python policy_contract.py' first to compile them."
        )

    approval_bytes = compile_teal(client, approval_source)
    clear_bytes = compile_teal(client, clear_source)

    global_schema = StateSchema(num_uints=4, num_byte_slices=1)  # creator, per_tx_cap, daily_cap, payment_asset
    local_schema = StateSchema(num_uints=2, num_byte_slices=0)   # spent_today, last_round

    app_args = [
        PER_TX_CAP.to_bytes(8, "big"),
        DAILY_CAP.to_bytes(8, "big"),
        PAYMENT_ASSET_ID.to_bytes(8, "big"),
    ]

    params = client.suggested_params()

    txn = ApplicationCreateTxn(
        sender=creator_address,
        sp=params,
        on_complete=OnComplete.NoOpOC,
        approval_program=approval_bytes,
        clear_program=clear_bytes,
        global_schema=global_schema,
        local_schema=local_schema,
        app_args=app_args,
    )

    signed_txn = txn.sign(creator_private_key)
    txid = client.send_transaction(signed_txn)
    print(f"Sent deploy txn: {txid}")

    result = wait_for_confirmation(client, txid, 4)
    app_id = result["application-index"]

    print("\n" + "=" * 50)
    print(f"DEPLOYED. Policy App ID: {app_id}")
    print(f"Per-tx cap:  {PER_TX_CAP / 1_000_000} ALGO")
    print(f"Daily cap:   {DAILY_CAP / 1_000_000} ALGO")
    print(f"Explorer:    https://lora.algokit.io/testnet/application/{app_id}")
    print(f"Deploy txn:  https://lora.algokit.io/testnet/transaction/{txid}")
    print("=" * 50)
    print(f"\nExport this for the next steps:\n  export POLICY_APP_ID={app_id}")

    with open("app_id.txt", "w") as f:
        f.write(str(app_id))


if __name__ == "__main__":
    main()
