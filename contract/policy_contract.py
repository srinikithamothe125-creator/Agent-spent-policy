"""
Agent Spend Policy Engine - Algorand Policy App
=================================================

This is the CORE of the "blockchain implementation" requirement.
It is a stateful Algorand smart contract that enforces spend caps
ON-CHAIN, inside an atomic transaction group, rather than in
off-chain backend code.

How enforcement works
----------------------
A "spend" is only valid if submitted as an ATOMIC GROUP of exactly
2 transactions:

    Gtxn[0] = App call to THIS contract, args = ["spend", category]
    Gtxn[1] = Payment (or AssetTransfer) txn, sender = the agent,
              amount = the spend amount, receiver = the vendor

The contract asserts (all on-chain, all mandatory):
    1. Group size is exactly 2
    2. This app call is txn index 0
    3. The payment txn (index 1) is sent by the same account calling
       this app (agent can't pay on behalf of someone else)
    4. spend_amount <= per_tx_cap        (global policy)
    5. running_total_today + spend_amount <= daily_cap

If ANY assertion fails, the WHOLE GROUP fails atomically -> the
payment never happens. This is what makes policy enforcement
structural instead of advisory.

Global state (set at contract creation):
    creator          -> admin address allowed to update caps
    per_tx_cap       -> max amount allowed per single transaction
    daily_cap        -> max total amount allowed per agent per day
    payment_asset_id -> 0 for ALGO, or an ASA id for a stablecoin/mock token

Local state (per agent, requires the agent account to OPT IN):
    spent_today  -> running total spent today
    last_round   -> last round a spend was recorded (used for day rollover)

Usage
-----
    python policy_contract.py
This writes policy_approval.teal and policy_clear.teal, which
deploy.py then compiles and deploys to Algorand testnet.
"""

from pyteal import *

# Approx rounds per day on Algorand testnet (~2.8-3.3s/block -> tune as needed).
# For DEMO purposes during a hackathon, set this much lower (e.g. Int(20))
# so you can show the daily cap resetting live without waiting 24 hours.
ROUNDS_PER_DAY = Int(20)  # <-- DEMO VALUE. Change to ~28800 for a real 24h day.


def approval_program():
    creator_key = Bytes("creator")
    per_tx_cap_key = Bytes("per_tx_cap")
    daily_cap_key = Bytes("daily_cap")
    payment_asset_key = Bytes("payment_asset")

    spent_today_key = Bytes("spent_today")
    last_round_key = Bytes("last_round")

    # ---- Creation ----
    # app_args at creation: [per_tx_cap, daily_cap, payment_asset_id]
    on_create = Seq([
        App.globalPut(creator_key, Txn.sender()),
        App.globalPut(per_tx_cap_key, Btoi(Txn.application_args[0])),
        App.globalPut(daily_cap_key, Btoi(Txn.application_args[1])),
        App.globalPut(payment_asset_key, Btoi(Txn.application_args[2])),
        Approve(),
    ])

    # ---- Opt-in: agent registers with the policy engine ----
    on_opt_in = Seq([
        App.localPut(Txn.sender(), spent_today_key, Int(0)),
        App.localPut(Txn.sender(), last_round_key, Global.round()),
        Approve(),
    ])

    # ---- Admin: update caps ----
    # app_args: ["update_caps", new_per_tx_cap, new_daily_cap]
    on_update_caps = Seq([
        Assert(Txn.sender() == App.globalGet(creator_key)),
        App.globalPut(per_tx_cap_key, Btoi(Txn.application_args[1])),
        App.globalPut(daily_cap_key, Btoi(Txn.application_args[2])),
        Approve(),
    ])

    # ---- Core: spend request, must be Gtxn[0] of a 2-txn atomic group ----
    payment_txn_index = Txn.group_index() + Int(1)
    spend_amount = Gtxn[payment_txn_index].amount()

    is_new_day = Global.round() - App.localGet(Txn.sender(), last_round_key) > ROUNDS_PER_DAY
    running_total = If(is_new_day, Int(0), App.localGet(Txn.sender(), spent_today_key))
    new_total = running_total + spend_amount

    on_spend = Seq([
        Assert(Global.group_size() == Int(2)),
        Assert(Txn.group_index() == Int(0)),
        Assert(
            Or(
                Gtxn[payment_txn_index].type_enum() == TxnType.Payment,
                Gtxn[payment_txn_index].type_enum() == TxnType.AssetTransfer,
            )
        ),
        Assert(Gtxn[payment_txn_index].sender() == Txn.sender()),
        # --- policy check #1: per-transaction cap ---
        Assert(spend_amount <= App.globalGet(per_tx_cap_key)),
        # --- policy check #2: daily cumulative cap ---
        Assert(new_total <= App.globalGet(daily_cap_key)),
        # record the spend on-chain
        App.localPut(Txn.sender(), spent_today_key, new_total),
        App.localPut(Txn.sender(), last_round_key, Global.round()),
        Approve(),
    ])

    program = Cond(
        [Txn.application_id() == Int(0), on_create],
        [Txn.on_completion() == OnComplete.OptIn, on_opt_in],
        [Txn.on_completion() == OnComplete.CloseOut, Approve()],
        [Txn.on_completion() == OnComplete.UpdateApplication, Reject()],
        [Txn.on_completion() == OnComplete.DeleteApplication, Reject()],
        # Guard added: a NoOp call with zero args would otherwise crash on
        # Txn.application_args[0] below instead of cleanly rejecting.
        [Txn.application_args.length() == Int(0), Reject()],
        [Txn.application_args[0] == Bytes("update_caps"), on_update_caps],
        [Txn.application_args[0] == Bytes("spend"), on_spend],
        [Int(1), Reject()],  # fallback: unknown args -> reject cleanly
    )
    return program


def clear_state_program():
    return Approve()


if __name__ == "__main__":
    approval_teal = compileTeal(approval_program(), mode=Mode.Application, version=8)
    clear_teal = compileTeal(clear_state_program(), mode=Mode.Application, version=8)

    with open("policy_approval.teal", "w") as f:
        f.write(approval_teal)
    with open("policy_clear.teal", "w") as f:
        f.write(clear_teal)

    print("Compiled policy_approval.teal and policy_clear.teal")
