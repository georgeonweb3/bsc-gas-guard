---
name: bsc-gas-guard
description: |
  Read-only gas guard for BNB Chain (BSC): live gas price snapshot with
  cheap/expensive bands, per-transaction gas estimation in USD before
  signing, a hard gas-budget gate (OVER_BUDGET / REVERT exit codes), and
  batch-mint economics (expected net and break-even fill rate). Use before
  any paid or batch mint/claim on BSC, and whenever the BSC Mint Precheck
  verdict is PAID or the execution path involves a batch. Never signs,
  approves or pays. Built after the 2026-11-04 BBF batch paid $0.303 gas
  into a 4x intraday gas spike.
metadata:
  author: georgeonweb3 + Muse
  version: '1.0.1'
---

# BSC Gas Guard

Read-only gas protection for George Agbe's BNB Chain workflow. It answers
three questions before any transaction is signed:

1. **What does gas cost right now?** (`now`)
2. **What will THIS exact transaction cost?** (`estimate`)
3. **Is this mint/batch worth doing at this gas price?** (`batch`)

It never signs, approves or pays. Read-only RPC methods only
(`eth_gasPrice`, `eth_estimateGas`), with multi-RPC failover because BSC
public endpoints rate-limit and truncate under load.

## Why this exists (2026-11-04, BBF)

- The Binance Agentic Wallet `contract-call preview` simulates balance
  changes and risks, but returned `gasLimit: null` and **no fee estimate**
  on every mint that day. Gas was the one number never checked.
- BSC gas moved ~4x intraday: the morning's mints settled at
  0.078–0.085 gwei, a midday transfer at 0.143 gwei, and the afternoon's
  30-ticket BBF batch at **0.335 gwei** — 1,293,029 gas = **$0.303**,
  against a 57% fill rate. The batch netted about −$0.27 mostly on gas.
- A hard pre-sign estimate + budget gate would have stopped or shrunk
  that batch. That is this skill's job.

## Commands

```bash
# Network snapshot: median gas price across RPCs, band, cost table,
# comparison against the skill's own rolling 24h baseline.
python3 ./scripts/gas_guard.py now

# Estimate one exact transaction before signing (calldata from a file
# holding {"data": "0x..."} or inline --data). --max-gas-usd turns it
# into a gate: exit code 2 = OVER_BUDGET, 3 = reverts/unestimable.
python3 ./scripts/gas_guard.py estimate \
  --from 0xWALLET --to 0xCONTRACT --data-file call.json \
  --value 0 --max-gas-usd 0.05

# Batch economics: expected net and break-even fill rate at live gas.
python3 ./scripts/gas_guard.py batch --gas-units 1293029 --tickets 30 \
  --fee-usd 0.01 --payout-usd 0.0132 --fill-rate 0.57
```

## Gas bands (BSC, gwei)

| Band | Range | Meaning |
|---|---|---|
| CHEAP | < 0.10 | Morning-of-Nov-4 levels; normal minting fine |
| NORMAL | 0.10–0.20 | Fine for time-sensitive mints |
| EXPENSIVE | 0.20–0.35 | Only if the opportunity is expiring or clearly profitable net of gas |
| VERY_EXPENSIVE | ≥ 0.35 | Do not batch-mint; wait or shrink |

Every `now`/`estimate`/`batch` run also appends a sample to
`references/gas_history.jsonl`, building a local 24h baseline so the
verdict can say "gas is 2.4x its usual level right now", not just the
static band.

## Standing workflow

1. **Before any paid or batch mint** (anything beyond a single free
   mint), run `estimate` on the exact calldata with a `--max-gas-usd`
   budget. OVER_BUDGET or REVERT = do not sign; report and wait.
2. **Before any batch mint**, run `batch` with a realistic fill rate
   (competitive drops: assume ≤ 0.6 unless candidates were refreshed
   within the last minute). CANNOT_BREAK_EVEN_AT_THIS_GAS = do not run
   the batch at any fill rate; NEGATIVE_EXPECTED = only proceed on the
   user's explicit say-so with the number shown.
3. **Free single mints** under the hunter's auto-sign rule do not need a
   gas-guard run, but if `now` shows VERY_EXPENSIVE and the mint is not
   time-sensitive, prefer waiting for a cheaper window.
4. Where the wallet command itself supports `--gasLevel`
   (`market-order swap`, `wallet send`, limit orders — see the Binance
   Agentic Wallet skill's gas.md), LOW is the default suggestion when
   the user is not in a hurry. `contract-call` has no documented gas
   level; for those, timing and the budget gate are the levers.
5. Candidate-heavy calldata (proof mints like BBF): every extra
   candidate costs calldata + a state check even when it ends up
   skipped. Keep candidates close to maxTickets + a small buffer, and
   refresh claimed-status as late as possible before broadcast — stale
   candidates are pure gas waste.

## Limits, stated honestly

- A skill cannot lower BSC's gas price. It can only measure it, time
  around it, estimate before signing, and refuse bad trades.
- `eth_estimateGas` reflects the state at estimate time. For competitive
  mints the state moves (candidates get claimed), so treat the estimate
  as the cost of the calldata you are about to send, and the fill rate
  as a separate assumption to state out loud.
- BSC gas can spike between estimate and broadcast. The budget gate is
  a planning tool, not a price lock.
