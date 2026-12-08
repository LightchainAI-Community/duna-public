#!/usr/bin/env python3
"""
LCAI votable supply checker (NativeVotes, exact)

Reads Lightchain mainnet at a Governor snapshot block and prints:
  NativeVotes getPastTotalSupply (EL-resident LCAI)
  still in Hyperlane
  released onto mainnet (total minus Hyperlane)
  treasury / deployer / burn
  eligible ceiling = total - votes(treasury, deployer, burn, Hyperlane)
  circulating supply = 10B - burn - treasury - staked
    (staked = validator deposits / EL exits + worker stakes in WorkerRegistry)

This is NOT official Governor quorum/passage math. It is a ceiling:
the maximum voting power non-excluded holders could cast if all voted.

Also writes a timestamped .txt report next to the script:
  YYYY-MM-DD_LCAI_votable_report.txt

How to run
  python3 lcai_votable.py
  python3 lcai_votable.py --block 1991666

Needs: Python 3. No pip packages.
Needs an RPC that can eth_call historical state (public mainnet RPC works).
"""

from __future__ import annotations

import argparse
import json
import os
import urllib.request
from datetime import datetime

RPC = "https://rpc.mainnet.lightchain.ai"

NATIVE_VOTES = "0x0000000000000000000000000000000000001001"
WORKER_REGISTRY = "0x0000000000000000000000000000000000001002"

# Fixed max supply on Lightchain mainnet
CAP = 10_000_000_000.0

# Addresses whose NativeVotes are excluded from the eligible ceiling.
EXCLUDED = {
    "Treasury": "0x786eDe8C42Ca54E54c9dCECa9b30052CF4743389",
    "Deployer": "0xfbE810101064E326f871bf20576d8e42C75d5Dd7",
    "Burn (dead)": "0x000000000000000000000000000000000000dEaD",
    "Bridge (Hyperlane)": "0xEc7096A3116EE769457C939617375Ec1785AA6f1",
}

# IVotes selectors
SEL_GET_PAST_TOTAL_SUPPLY = "0x8e539e8c"  # getPastTotalSupply(uint256)
SEL_GET_PAST_VOTES = "0x3a46b1a8"  # getPastVotes(address,uint256)
SEL_GET_VOTES = "0x9ab24eb0"  # getVotes(address)


def rpc(method: str, params):
    body = json.dumps(
        {"jsonrpc": "2.0", "id": 1, "method": method, "params": params}
    ).encode()
    req = urllib.request.Request(
        RPC, data=body, headers={"Content-Type": "application/json"}
    )
    with urllib.request.urlopen(req, timeout=45) as resp:
        data = json.loads(resp.read().decode())
    if "error" in data:
        raise RuntimeError(data["error"])
    return data["result"]


def wei_to_lcai(hex_wei: str) -> float:
    return int(hex_wei, 16) / 10**18


def pad32(hex_no_0x: str) -> str:
    return hex_no_0x.rjust(64, "0")


def eth_call(data: str, at_block: int) -> str:
    return rpc("eth_call", [{"to": NATIVE_VOTES, "data": data}, hex(at_block)])


def past_total_supply(snapshot: int, head: int) -> float:
    """
    OZ IVotes: getPastTotalSupply(block) must be called from a later block.
    Call at min(head, snapshot+1).
    """
    call_at = snapshot + 1 if snapshot < head else head
    if call_at <= snapshot:
        # At chain head: use previous block as the timepoint.
        snapshot = head - 1
        call_at = head
    data = SEL_GET_PAST_TOTAL_SUPPLY + pad32(hex(snapshot)[2:])
    return wei_to_lcai(eth_call(data, call_at))


def past_votes(addr: str, snapshot: int, head: int) -> float:
    call_at = snapshot + 1 if snapshot < head else head
    timepoint = snapshot if snapshot < head else head - 1
    data = (
        SEL_GET_PAST_VOTES
        + pad32(addr[2:].lower())
        + pad32(hex(timepoint)[2:])
    )
    return wei_to_lcai(eth_call(data, call_at))


def balance(addr: str, at_block: int) -> float:
    return wei_to_lcai(rpc("eth_getBalance", [addr, hex(at_block)]))


def fmt(n: float) -> str:
    return f"{n:,.2f}"


def main() -> None:
    p = argparse.ArgumentParser(description="LCAI eligible voting power")
    p.add_argument(
        "--block",
        default="latest",
        help="decimal or hex snapshot block, or 'latest'",
    )
    args = p.parse_args()

    head = int(rpc("eth_blockNumber", []), 16)
    if args.block == "latest":
        # Checkpoints are finalized at the previous block.
        snapshot = head - 1
        block_note = f"latest-1 (head {head:,})"
    else:
        raw = str(args.block)
        snapshot = int(raw, 16) if raw.startswith("0x") else int(raw)
        block_note = "requested snapshot"
        if snapshot >= head:
            raise SystemExit(
                f"snapshot {snapshot} is not before head {head}; "
                "use --block latest or a mined block"
            )

    total = past_total_supply(snapshot, head)

    # Collect report lines for screen + file
    lines = []

    now = datetime.now()
    run_stamp = now.strftime("%Y-%m-%d %H:%M:%S")
    lines.append(f"LCAI votable supply  |  run at {run_stamp}")
    lines.append(f"RPC                         {RPC}")
    lines.append(f"Snapshot block              {snapshot:,}  ({block_note})")
    lines.append(f"Call block (IVotes)         {min(head, snapshot + 1):,}")
    lines.append("")
    lines.append(f"getPastTotalSupply          {fmt(total)}")
    lines.append(f"Gap vs 10B cap              {fmt(CAP - total)}")
    lines.append("  (validator deposits / other EL exits; not in NativeVotes)")
    lines.append("")

    excluded_sum = 0.0
    hyp_votes = 0.0
    rows = []
    burn_bal = 0.0
    treasury_bal = 0.0
    for name, addr in EXCLUDED.items():
        v = past_votes(addr, snapshot, head)
        b = balance(addr, snapshot)
        excluded_sum += v
        if "Hyperlane" in name:
            hyp_votes = v
        if "Burn" in name:
            burn_bal = b
        if "Treasury" in name:
            treasury_bal = b
        note = ""
        if abs(v - b) > 1e-9:
            note = f"  votes!=bal by {fmt(v - b)}"
        rows.append((name, addr, v, b, note))

    released = total - hyp_votes
    eligible = total - excluded_sum

    lines.append(f"Still in Hyperlane          {fmt(hyp_votes)}")
    lines.append(f"  {EXCLUDED['Bridge (Hyperlane)']}")
    lines.append(f"Released to wallets         {fmt(released)}")
    lines.append("  (getPastTotalSupply minus Hyperlane votes)")
    lines.append("")
    for name, addr, v, b, note in rows:
        if "Hyperlane" in name:
            continue
        lines.append(f"{name:<24} votes={fmt(v):>16}  bal={fmt(b):>16}{note}")
        lines.append(f"  {addr}")
    lines.append("")
    lines.append(f"Excluded voting power       {fmt(excluded_sum)}")
    lines.append(f"Eligible ceiling            {fmt(eligible)}")
    lines.append(f"50% majority line           {fmt(eligible / 2)}")
    lines.append("")
    lines.append("Eligible = getPastTotalSupply minus votes of treasury,")
    lines.append("deployer, burn, and Hyperlane. Ceiling only; not quorum.")
    lines.append("Governor quorum is 3% of configured supply, on-chain.")
    lines.append("")

    # Circulating supply
    # staked = validator deposits (gap vs 10B) + worker stakes held in WorkerRegistry
    validator_staked = CAP - total
    worker_staked = balance(WORKER_REGISTRY, snapshot)
    staked = validator_staked + worker_staked
    circulating = CAP - burn_bal - treasury_bal - staked

    lines.append("--- Circulating supply ---")
    lines.append(f"Cap (fixed)                 {fmt(CAP)}")
    lines.append(f"Burn                        {fmt(burn_bal)}")
    lines.append(f"Treasury held               {fmt(treasury_bal)}")
    lines.append(f"Staked                      {fmt(staked)}")
    lines.append(f"  validator deposits        {fmt(validator_staked)}")
    lines.append(f"  worker stakes (WorkerReg) {fmt(worker_staked)}")
    lines.append(f"  {WORKER_REGISTRY}")
    lines.append(f"Circulating supply          {fmt(circulating)}")
    lines.append("  (10B - burn - treasury - staked)")

    # Print to screen
    report = "\n".join(lines)
    print(report)

    # Save to file next to the script
    script_dir = os.path.dirname(os.path.abspath(__file__))
    date_str = now.strftime("%Y-%m-%d")
    filename = f"{date_str}_LCAI_votable_report.txt"
    out_path = os.path.join(script_dir, filename)
    with open(out_path, "w", encoding="utf-8") as f:
        f.write(report + "\n")
    print(f"\nReport saved to: {out_path}")


if __name__ == "__main__":
    main()
