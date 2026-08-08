# Agent Spend Policy Engine — Algorand x402 Skeleton

A minimal but REAL end-to-end system: an Algorand smart contract enforces
spend policy on-chain, wired into a mandatory x402 (HTTP 402) payment flow.

## Why this structure maps to your evaluation criteria

- **Blockchain Implementation (20 marks)** -> `contract/policy_contract.py`
  is a real PyTeal stateful app. Policy checks (per-tx cap, daily cap) run
  INSIDE the approval program, not in backend Python — this is what makes
  it a genuine blockchain implementation instead of a database with a
  blockchain "receipt" bolted on.
- **Development Progress (20 marks)** -> the three pieces (contract,
  server, client) are independently runnable and testable, so you can
  demo incremental progress even if you don't finish every stretch goal.
- **Solution / PPT (10 marks)** -> the atomic-group rejection demo
  (see "Demo script" below) is your single best visual — show it live.

## Setup

```bash
pip install -r requirements.txt
```

### 1. Create and fund two testnet accounts

You need two Algorand TESTNET accounts:
- **Creator/admin account** — deploys and administers the policy
- **Agent account** — the "AI agent" that spends

Easiest way to get both: install AlgoKit (`pipx install algokit`) and run
`algokit generate account` twice, or use `goal account new` if you have
the Algorand sandbox. Either way you need each account's **25-word
mnemonic** and its **address**.

Fund BOTH addresses with testnet ALGO at:
https://bank.testnet.algorand.network/
(paste the address, request funds — a few ALGO each is plenty)

### 2. Configure environment variables

Copy `.env.example` to `.env` in the project root and fill in the real
mnemonics/addresses. All three scripts (`deploy.py`, `x402_server.py`,
`agent_client.py`) auto-load `.env` via `python-dotenv` as long as you
run them from a directory containing it (simplest: keep one `.env` at
the project root and run every command from there with `python
contract/deploy.py` style paths, or copy `.env` into each subfolder).

Minimum required variables per script:
- `deploy.py` needs: `CREATOR_MNEMONIC`
- `x402_server.py` needs: `POLICY_APP_ID`, `VENDOR_ADDRESS`
- `agent_client.py` needs: `POLICY_APP_ID`, `AGENT_MNEMONIC`

## Run order

1. **Compile the contract:**
   ```bash
   cd contract
   python policy_contract.py
   ```
   Produces `policy_approval.teal` and `policy_clear.teal` in that folder.

2. **Deploy to testnet:**
   ```bash
   python deploy.py
   ```
   The script checks your creator account has a balance and that the
   `.teal` files exist before deploying, and fails with a clear message
   if not. On success it prints the **Policy App ID** and explorer links
   — copy the `export POLICY_APP_ID=...` line it prints.

3. **Start the x402 server** (in a new terminal):
   ```bash
   cd server
   export POLICY_APP_ID=<id from step 2>
   export VENDOR_ADDRESS=<an address to receive payment - can be the creator's>
   python x402_server.py
   ```
   Leave this running — it listens on `http://localhost:4021`.

4. **Run the agent client** (in another terminal):
   ```bash
   cd client
   export POLICY_APP_ID=<id from step 2>
   python agent_client.py
   ```
   First run opts the agent into the policy app (one-time on-chain txn),
   then requests the resource, gets a 402, builds the atomic group,
   retries, and — if within caps — gets the resource back with a real
   on-chain transaction id you can open on the explorer.

5. **Deliberately trigger a rejection** (your best demo moment):
   ```bash
   python agent_client.py --amount 9000000
   ```
   Use an amount above your deployed `PER_TX_CAP` (see `deploy.py`,
   default cap is 5 ALGO = 5000000 microAlgos). You should see a 402
   response with `"error": "payment rejected by on-chain policy engine"`
   and no new transaction on the explorer — proof nothing moved.

6. **Inspect on-chain policy state live** (great for Q&A):
   ```
   http://localhost:4021/policy/state/<AGENT_ADDRESS>
   ```
   Open this in a browser or `curl` it — shows the real global caps and
   the agent's real `spent_today` / `last_round` pulled straight from
   algod, no database in between.

## Troubleshooting

- **`ERROR: Creator account has 0 ALGO`** — fund it at the testnet
  dispenser link above, wait a few seconds, retry.
- **`policy_approval.teal not found`** — run `python policy_contract.py`
  in `contract/` before `deploy.py`.
- **Client hangs on first request** — check the server terminal is
  actually running and `RESOURCE_URL` in the client matches its port
  (default `4021`).
- **`TransactionPool.Remember: overspend`** — the agent account itself
  needs ALGO to pay the spend amount plus fees, separate from the
  creator account.

## Demo script (do this live, in this order)

1. Show the deployed App ID on the Algorand testnet explorer — proves
   real blockchain deployment, not a mock.
2. Run `agent_client.py` once with an amount UNDER the per-tx cap —
   show the 402 → atomic group → 200 OK with a receipt containing a
   real `txid`. Click the receipt's explorer link live.
3. Edit `RESOURCE_PRICE` in the server (or the amount logic) to exceed
   the per-tx cap, or run the client repeatedly until the daily cap is
   hit — show the request now returning a rejection, with NOTHING
   settled on-chain (no payment moved). This is your strongest proof
   that policy enforcement is structural, not advisory.
4. Point out in the pitch: the policy check and the payment are in the
   SAME atomic transaction group — there is no window where a payment
   could go through without the on-chain policy check succeeding.

## Live dashboard (real transactions, browser UI)

`dashboard_live.html` is a standalone browser dashboard that connects to
your running `x402_server.py` and shows/triggers REAL Algorand testnet
transactions — no mock data.

1. Make sure `server/.env` has `AGENT_MNEMONIC` set (same file you already
   copied there works — the mnemonic is only ever used server-side, never
   sent to the browser).
2. Start the server as usual:
   ```bash
   cd server
   export POLICY_APP_ID=<your app id>
   python3 x402_server.py
   ```
3. Open `dashboard_live.html` directly in your browser (double-click it,
   or File > Open).
4. In the dashboard, confirm "Server URL" is `http://localhost:4021`,
   paste your **agent's address** in the "Agent Address" field, click
   **Connect**.
5. Use the amount field + "Submit within cap" button to fire a real
   spend — it signs and submits a genuine atomic group and you'll see
   the ledger table update with a real, clickable transaction id.
6. Click "Submit over cap (force rejection)" to demo the policy blocking
   an overspend live, with zero funds moving.

This is safe to leave running during judging — every click is a real,
small testnet transaction (a few thousandths of an ALGO in fees), and
your account balance is testnet-only play money.

## Stretch goals (only after the above works end-to-end)

- Kill-switch: rekey the agent account to freeze it instantly.
- Reputation ASA: non-transferable token gating higher caps.
- Dashboard: poll the Algorand Indexer for this app's transactions and
  local state, render spend-vs-cap per agent.
- Native multisig escalation for high-value spends.

Get the core loop (steps 1–4 above) rock solid and reproducible before
touching any of these — judges reward a working core over an ambitious
but broken feature list.
