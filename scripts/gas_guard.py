#!/usr/bin/env python3
"""BSC Gas Guard - read-only gas price snapshot, transaction gas estimation,
budget gating and batch-mint economics for BNB Chain (BSC, chainId 56).

Built after the 2026-11-04 BBF batch mint: the baw contract-call preview
returned no gas cost (gasLimit null), BSC gas spiked ~4x intraday
(0.08 -> 0.335 gwei), and a 30-ticket batch paid $0.303 gas for a 57% fill.
This tool exists so no mint is ever signed blind on gas again.

Read-only by design: eth_gasPrice / eth_estimateGas / eth_getBalance only.
Never signs, approves or pays. Pure stdlib. Multi-RPC failover because BSC
public endpoints rate-limit and truncate under load (observed repeatedly).

Usage:
  gas_guard.py now [--out report.json]
  gas_guard.py estimate --from ADDR --to ADDR (--data HEX | --data-file F)
                        [--value WEIGHT] [--max-gas-usd USD] [--out report.json]
  gas_guard.py batch --gas-units N --tickets N --fee-usd F --payout-usd P
                     [--fill-rate 0.57] [--out report.json]
  gas_guard.py --selftest
"""
import argparse, json, statistics, subprocess, sys, time, os

RPCS = [
    "https://bsc-dataseed.binance.org",
    "https://bsc-dataseed1.binance.org",
    "https://bsc-dataseed2.binance.org",
    "https://bsc-dataseed3.binance.org",
    "https://bsc-dataseed4.binance.org",
    "https://bsc-dataseed1.defibit.io",
    "https://bsc-dataseed.ninicoin.io",
    "https://bsc.rpc.blxrbdn.com",
    "https://bsc-rpc.publicnode.com",
]
HISTORY = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                       "..", "references", "gas_history.jsonl")

# Static BSC bands in gwei, grounded in 2026-11-04 observations:
# morning mints settled at 0.078-0.085, midday transfer at 0.143,
# afternoon batch spiked to 0.335.
def band(gwei):
    if gwei < 0.10: return "CHEAP"
    if gwei < 0.20: return "NORMAL"
    if gwei < 0.35: return "EXPENSIVE"
    return "VERY_EXPENSIVE"

def rpc(method, params, urls=None, attempts=2):
    """Return (result, url) from the first endpoint that answers, else (None, errors)."""
    payload = json.dumps({"jsonrpc": "2.0", "id": 1, "method": method, "params": params})
    errors = []
    for url in (urls or RPCS):
        for _ in range(attempts):
            try:
                out = subprocess.run(["curl", "-m", "20", "-s", "-X", "POST", url,
                                      "-H", "Content-Type: application/json", "-d", payload],
                                     capture_output=True, text=True, timeout=25)
                if out.stdout.strip().startswith("{"):
                    j = json.loads(out.stdout)
                    if "result" in j and j["result"] is not None:
                        return j["result"], url
                    if "error" in j:
                        errors.append(f"{url}: {j['error'].get('message','?')[:80]}")
                        break  # deterministic error (e.g. revert): endpoint answered
            except Exception as e:
                errors.append(f"{url}: {e}")
            time.sleep(0.5)
    return None, errors

def gas_price_samples(max_urls=6):
    """eth_gasPrice from several endpoints; returns list of gwei floats."""
    samples = []
    for url in RPCS[:max_urls]:
        res, used = rpc("eth_gasPrice", [], urls=[url], attempts=1)
        if isinstance(res, str) and res.startswith("0x"):
            samples.append(int(res, 16) / 1e9)
    return samples

def bnb_usd():
    """Live BNB/USD from Binance public ticker, DexScreener as fallback."""
    try:
        out = subprocess.run(["curl", "-m", "15", "-s",
                              "https://api.binance.com/api/v3/ticker/price?symbol=BNBUSDT"],
                             capture_output=True, text=True, timeout=20)
        return float(json.loads(out.stdout)["price"]), "binance ticker"
    except Exception:
        pass
    try:
        out = subprocess.run(["curl", "-m", "15", "-s",
                              "https://api.coingecko.com/api/v3/simple/price?ids=binancecoin&vs_currencies=usd"],
                             capture_output=True, text=True, timeout=20)
        return float(json.loads(out.stdout)["binancecoin"]["usd"]), "coingecko"
    except Exception:
        return None, None

def record_history(gwei):
    try:
        os.makedirs(os.path.dirname(HISTORY), exist_ok=True)
        with open(HISTORY, "a") as f:
            f.write(json.dumps({"ts": int(time.time()), "gwei": round(gwei, 4)}) + "\n")
    except Exception:
        pass

def baseline_24h():
    try:
        now = int(time.time())
        vals = []
        with open(HISTORY) as f:
            for line in f:
                try:
                    d = json.loads(line)
                    if now - d["ts"] <= 86400:
                        vals.append(d["gwei"])
                except Exception:
                    pass
        if len(vals) >= 5:
            return statistics.median(vals), len(vals)
    except Exception:
        pass
    return None, 0

def snapshot():
    samples = gas_price_samples()
    if not samples:
        return {"ok": False, "error": "no RPC returned eth_gasPrice"}
    gwei = statistics.median(samples)
    record_history(gwei)
    base, n = baseline_24h()
    price, src = bnb_usd()
    out = {
        "ok": True,
        "gwei_median": round(gwei, 4),
        "gwei_samples": [round(s, 4) for s in samples],
        "band": band(gwei),
        "baseline_24h_median_gwei": (round(base, 4) if base else None),
        "baseline_samples": n,
        "vs_baseline_x": (round(gwei / base, 2) if base else None),
        "bnb_usd": price, "bnb_usd_source": src,
        "cost_table_usd": {},
    }
    if price:
        for units in (21000, 50000, 100000, 250000, 615826, 1000000, 1293029):
            usd = units * gwei * 1e-9 * price
            out["cost_table_usd"][str(units)] = round(usd, 4)
    return out

def estimate(from_addr, to_addr, data, value_wei, max_gas_usd):
    tx = {"from": from_addr, "to": to_addr, "data": data}
    if value_wei:
        tx["value"] = hex(value_wei)
    estimates, errors = [], []
    for url in RPCS[:6]:
        res, used = rpc("eth_estimateGas", [tx], urls=[url], attempts=1)
        if isinstance(res, str) and res.startswith("0x"):
            estimates.append(int(res, 16))
        else:
            errors.append(str(used)[:120])
    snap = snapshot()
    if not estimates:
        return {"ok": False, "verdict": "REVERT_OR_UNESTIMABLE",
                "detail": "eth_estimateGas failed on every endpoint; the call likely reverts in current state. Do not sign.",
                "errors": errors[:4], "snapshot": snap}
    units = int(statistics.median(estimates))
    gwei = snap.get("gwei_median")
    price = snap.get("bnb_usd")
    cost_bnb = units * gwei * 1e-9 if gwei else None
    cost_usd = cost_bnb * price if (cost_bnb is not None and price) else None
    verdict = "PROCEED"
    if max_gas_usd is not None and cost_usd is not None and cost_usd > max_gas_usd:
        verdict = "OVER_BUDGET"
    elif snap.get("band") in ("EXPENSIVE", "VERY_EXPENSIVE"):
        verdict = "CAUTION_EXPENSIVE_GAS"
    return {
        "ok": True, "verdict": verdict,
        "gas_units_median": units,
        "gas_units_samples": estimates,
        "gwei": gwei, "band": snap.get("band"),
        "est_cost_bnb": (round(cost_bnb, 8) if cost_bnb else None),
        "est_cost_usd": (round(cost_usd, 4) if cost_usd else None),
        "max_gas_usd": max_gas_usd,
        "cost_at_0_10_gwei_usd": (round(units * 0.10e-9 * price, 4) if price else None),
        "note": "Estimate is against current chain state; a state change before broadcast (allowance spent, candidates claimed) changes the real cost.",
        "snapshot": snap,
    }

def batch(gas_units, tickets, fee_usd, payout_usd, fill_rate, gwei_override=None):
    snap = snapshot()
    gwei = gwei_override if gwei_override else snap.get("gwei_median")
    price = snap.get("bnb_usd")
    gas_usd = gas_units * gwei * 1e-9 * price if (gwei and price) else None
    filled = tickets * fill_rate
    proceeds = filled * payout_usd
    fees = filled * fee_usd
    net = (proceeds - fees - gas_usd) if gas_usd is not None else None
    margin = payout_usd - fee_usd
    breakeven_fill = None
    if margin > 0 and tickets > 0 and gas_usd is not None:
        breakeven_fill = round(gas_usd / (tickets * margin), 3)
    verdict = "NEGATIVE_EXPECTED" if (net is not None and net < 0) else "POSITIVE_EXPECTED"
    if breakeven_fill is not None and breakeven_fill > 1:
        verdict = "CANNOT_BREAK_EVEN_AT_THIS_GAS"
    return {"ok": True, "verdict": verdict, "gwei": gwei, "band": snap.get("band"),
            "bnb_usd": price, "gas_units": gas_units,
            "gas_cost_usd": (round(gas_usd, 4) if gas_usd else None),
            "tickets": tickets, "assumed_fill_rate": fill_rate,
            "expected_filled": round(filled, 1),
            "expected_proceeds_usd": round(proceeds, 4),
            "expected_fees_usd": round(fees, 4),
            "expected_net_usd": (round(net, 4) if net is not None else None),
            "breakeven_fill_rate": breakeven_fill,
            "snapshot": snap}

def selftest():
    assert band(0.08) == "CHEAP" and band(0.15) == "NORMAL"
    assert band(0.335) == "EXPENSIVE" and band(0.5) == "VERY_EXPENSIVE"
    # 1,293,029 units at 0.335 gwei and $699 = $0.303 (the 2026-11-04 BBF batch)
    assert abs(1293029 * 0.335e-9 * 699 - 0.3028) < 0.001
    # 615,826 units at 0.0798 gwei and $699.77 = $0.0344 (the single ticket)
    assert abs(615826 * 0.0798e-9 * 699.77 - 0.0344) < 0.001
    print("selftest OK")

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--selftest", action="store_true")
    sub = ap.add_subparsers(dest="cmd")
    n = sub.add_parser("now"); n.add_argument("--out")
    e = sub.add_parser("estimate")
    e.add_argument("--from", dest="frm", required=True)
    e.add_argument("--to", required=True)
    e.add_argument("--data"); e.add_argument("--data-file")
    e.add_argument("--value", type=int, default=0)
    e.add_argument("--max-gas-usd", type=float)
    e.add_argument("--out")
    b = sub.add_parser("batch")
    b.add_argument("--gas-units", type=int, required=True)
    b.add_argument("--tickets", type=int, required=True)
    b.add_argument("--fee-usd", type=float, required=True)
    b.add_argument("--payout-usd", type=float, required=True)
    b.add_argument("--fill-rate", type=float, default=1.0)
    b.add_argument("--gwei", type=float, help="override gas price (hindsight / what-if)")
    b.add_argument("--out")
    args = ap.parse_args()
    if args.selftest:
        selftest(); return
    if args.cmd == "now":
        res = snapshot()
    elif args.cmd == "estimate":
        data = args.data
        if args.data_file:
            data = json.load(open(args.data_file))["data"]
        if not data:
            print("estimate needs --data or --data-file"); sys.exit(1)
        res = estimate(args.frm, args.to, data, args.value, args.max_gas_usd)
        if res.get("verdict") == "OVER_BUDGET":
            print(json.dumps(res, indent=1)); sys.exit(2)
        if res.get("verdict") == "REVERT_OR_UNESTIMABLE":
            print(json.dumps(res, indent=1)); sys.exit(3)
    elif args.cmd == "batch":
        res = batch(args.gas_units, args.tickets, args.fee_usd, args.payout_usd, args.fill_rate, args.gwei)
    else:
        ap.print_help(); return
    print(json.dumps(res, indent=1))
    out = getattr(args, "out", None)
    if out:
        with open(out, "w") as f:
            json.dump(res, f, indent=1)

if __name__ == "__main__":
    main()
