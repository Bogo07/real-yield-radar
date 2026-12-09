"""Read-only Aave V3 Ethereum base supply rates. No wallet or transaction signing."""
import datetime as dt
import json
import math
import os
import urllib.request
from pathlib import Path
from html import escape

POOL = "0x87870Bca3F3fD6335C3F4ce8392D69350B4fA4E2"
ASSETS = {"USDC": "0xA0b86991c6218b36c1d19D4a2e9Eb0cE3606eB48",
          "USDT": "0xdAC17F958D2ee523a2206206994597C13D831ec7"}
SELECTOR = "35ea6a75"  # getReserveData(address)
YEAR = 31536000

def apr_apy(ray):
    if not isinstance(ray, int) or not 0 <= ray < 2**128:
        raise ValueError("Invalid liquidity rate")
    apr = ray / 10**27
    return apr * 100, math.expm1(YEAR * math.log1p(apr / YEAR)) * 100

def decode_reserve(result):
    if not isinstance(result, str) or not result.startswith("0x") or len(result) != 2 + 15 * 64:
        raise ValueError("Unexpected ReserveDataLegacy ABI")
    words = [int(result[i:i+64], 16) for i in range(2, len(result), 64)]
    config = words[0]
    apr, apy = apr_apy(words[2])
    return {"base_supply_apr_pct": apr, "base_supply_apy_pct": apy,
            "active": bool(config & (1 << 56)),
            "frozen": bool(config & (1 << 57)),
            "paused": bool(config & (1 << 60))}

def rpc(url, method, params):
    body = json.dumps({"jsonrpc":"2.0","id":1,"method":method,"params":params}).encode()
    req = urllib.request.Request(url, data=body, headers={"Content-Type":"application/json"})
    with urllib.request.urlopen(req, timeout=20) as res:
        reply = json.load(res)
    if "error" in reply or "result" not in reply:
        raise ValueError("RPC returned an error")
    return reply["result"]

def collect(url):
    if int(rpc(url, "eth_chainId", []), 16) != 1:
        raise ValueError("Expected Ethereum mainnet")
    block = rpc(url, "eth_getBlockByNumber", ["finalized", False])
    tag = block["number"]
    rows = []
    for symbol, address in ASSETS.items():
        data = "0x" + SELECTOR + address[2:].lower().rjust(64, "0")
        row = decode_reserve(rpc(url, "eth_call", [{"to": POOL, "data": data}, tag]))
        rows.append({"asset":symbol, "asset_address":address, **row})
    return {"chain_id":1, "protocol":"Aave V3", "pool":POOL, "block":int(tag,16),
            "block_time_utc":dt.datetime.fromtimestamp(int(block["timestamp"],16),dt.timezone.utc).isoformat(),
            "observations":rows, "method":"getReserveData(address); supply APR converted to APY; token rewards excluded"}

def main():
    url = os.environ.get("ETH_RPC_URL")
    if not url:
        raise SystemExit("Set ETH_RPC_URL to an approved read-only RPC provider. No fallback data is published.")
    snapshot = collect(url)
    output = Path("onchain-preview")
    output.mkdir(exist_ok=True)
    (output / "snapshot.json").write_text(json.dumps(snapshot, indent=2), encoding="utf-8")
    rows = "".join("<tr><td>"+escape(r["asset"])+"</td><td>"+format(r["base_supply_apr_pct"],".3f")+"%</td><td>"+format(r["base_supply_apy_pct"],".3f")+"%</td><td>"+escape("active" if r["active"] and not r["frozen"] and not r["paused"] else "restricted/inactive")+"</td></tr>" for r in snapshot["observations"])
    page = """<!doctype html><html lang="en"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>RealYield Radar – Aave supply rates preview</title><style>body{font:1rem/1.6 system-ui;max-width:52rem;margin:auto;padding:1.5rem;color:#17233c}table{width:100%;border-collapse:collapse}th,td{text-align:left;padding:.6rem;border-bottom:1px solid #ccc}</style><h1>RealYield Radar</h1><p>Experimental on-chain monitor. Aave V3 Ethereum.</p>"""
    page += "<p>Finalized block "+str(snapshot["block"])+" | "+escape(snapshot["block_time_utc"])+"</p><table><thead><tr><th>Asset</th><th>Supply APR</th><th>Estimated APY</th><th>Reserve status</th></tr></thead><tbody>"+rows+"</tbody></table>"
    page += "<h2>Method and limitations</h2><p>Read directly from the Aave pool contract. APY annualizes the current base supply APR using per-second compounding; actual returns vary. Rewards, fees and taxes are excluded. No safety rating, no investment recommendation. Smart-contract, asset depeg, liquidity and capital loss risks remain.</p><p><a href='snapshot.json'>Download observation JSON</a> · <a href='https://aave.com/docs/aave-v3/smart-contracts/pool'>Aave documentation</a></p></html>"
    (output / "index.html").write_text(page, encoding="utf-8")

if __name__ == "__main__":
    main()
