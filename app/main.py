"""Rug Radar Agent - a Solana token due-diligence agent.

Paste a Solana mint (or pick an example). A fixed investigation plan calls the CoinGecko Pro
onchain API (token info/security, top holders, pools, recent trades) plus a public Solana RPC,
streams every tool call to the browser as a step log, then a transparent rule engine turns the
findings into one verdict: Looks OK, Careful or Avoid. Every reason cites the step it came from.

No LLM is used: planner -> tools -> rules -> templated verdict. The CoinGecko key is read from
the environment, used server-side only, and never sent to the browser, logged or returned.
Not financial advice.
"""
from __future__ import annotations

import asyncio
import json
import os
import re
import time
from datetime import datetime, timezone
from pathlib import Path

import httpx
from fastapi import FastAPI, Query
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles

ROOT = Path(__file__).resolve().parent.parent
API = "https://pro-api.coingecko.com/api/v3"
TTL = int(os.environ.get("RADAR_TTL", "300"))
RPCS = [u for u in os.environ.get("SOLANA_RPC_URLS", "https://api.mainnet-beta.solana.com,https://solana-mainnet.gateway.tatum.io").split(",") if u]
MINT_RE = re.compile(r"^[1-9A-HJ-NP-Za-km-z]{32,44}$")
PRESETS = [
    {"symbol": "JUP", "name": "Jupiter", "mint": "JUPyiwrYJFskUPiHa7hkeR8VUtAeFoSYbKedZNsDvCN"},
    {"symbol": "BONK", "name": "Bonk", "mint": "DezXAZ8z7PnrnRJjz3wXBoRgixCa6xjnB7YaB1pPB263"},
]
# Pools only count when the other side is one of these (the pool-spam filter, rule 1).
SOL = "So11111111111111111111111111111111111111112"
USDC = "EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v"
USDT = "Es9vMFrzaCERmJfrF4H2FYD4KCoNkY11McCe8BenwNYB"
QUOTES = {SOL: "SOL", USDC: "USDC", USDT: "USDT"}
RESERVE_VOL_MAX = 1000  # rule 2: drop pools whose reserve is more than 1000x their 24h volume
CATS = ["Security", "Holders", "Liquidity", "Age", "Trading", "Chain check"]


def _load_dotenv() -> None:
    env = ROOT / ".env"
    if env.exists():
        for line in env.read_text().splitlines():
            k, _, v = line.partition("=")
            if k.strip() and v.strip():
                os.environ.setdefault(k.strip(), v.strip().strip("'\""))


_load_dotenv()
KEY = os.environ.get("COINGECKO_API_KEY", "").strip()

app = FastAPI(title="Rug Radar Agent", docs_url=None, redoc_url=None)
_cache: dict[str, dict] = {}


def now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def fnum(v):
    try:
        x = float(v)
        return x if x == x else None
    except (TypeError, ValueError):
        return None


def usd(x) -> str:
    if x is None:
        return "n/a"
    a = abs(x)
    if a >= 1e9: return f"\x24{x/1e9:.2f}B"
    if a >= 1e6: return f"\x24{x/1e6:.2f}M"
    if a >= 1e3: return f"\x24{x/1e3:.1f}K"
    if a >= 1: return f"\x24{x:,.2f}"
    if a == 0: return "\x240"
    return f"\x24{x:.4f}"


def short(a: str) -> str:
    return f"{a[:4]}…{a[-4:]}" if a and len(a) > 10 else (a or "?")


def parse_ts(s: str | None):
    try:
        return datetime.fromisoformat((s or "").replace("Z", "+00:00"))
    except ValueError:
        return None


def age_text(h: float | None) -> str:
    if h is None: return "unknown"
    if h < 1: return f"{max(h * 60, 1):.0f} min"
    if h < 48: return f"{h:.0f}h"
    d = h / 24
    return f"{d:.0f} days" if d < 365 else f"{d/365:.1f} years"


def cached(key: str, ttl: int):
    hit = _cache.get(key)
    if hit and time.time() - hit["t"] < ttl:
        return hit["v"]
    return None


def put(key: str, v):
    _cache[key] = {"t": time.time(), "v": v}
    return v


async def cg(c: httpx.AsyncClient, path: str, params: dict | None = None, ttl: int = TTL):
    """GET a CoinGecko Pro endpoint. Returns (json, fetched_at_iso, display_endpoint)."""
    shown = path + ("?" + "&".join(f"{k}={v}" for k, v in params.items()) if params else "")
    ck = "cg:" + shown
    hit = cached(ck, ttl)
    if hit:
        return hit
    last = None
    for attempt in range(3):
        r = await c.get(API + path, params=params, headers={"x-cg-pro-api-key": KEY, "accept": "application/json"})
        if r.status_code == 429:
            await asyncio.sleep(1.2 * (attempt + 1)); continue
        last = r.status_code
        if r.status_code >= 400:
            return ({"_status": r.status_code}, now_iso(), shown)
        return put(ck, (r.json(), now_iso(), shown))
    return ({"_status": last or 429}, now_iso(), shown)


async def rpc(c: httpx.AsyncClient, method: str, params: list):
    errs = []
    for url in RPCS:
        for attempt in range(2):
            try:
                r = await c.post(url, json={"jsonrpc": "2.0", "id": 1, "method": method, "params": params}, timeout=12)
                j = r.json()
                if "result" in j:
                    return j["result"], now_iso(), url.split("//")[-1].split("/")[0]
                errs.append(str(j.get("error", {}).get("code")))
            except Exception as e:  # noqa: BLE001
                errs.append(type(e).__name__)
            await asyncio.sleep(0.6)
    return None, now_iso(), "rpc failed (" + ",".join(errs[-2:]) + ")"


def rel_id(item: dict, k: str) -> str:
    return (((item.get("relationships") or {}).get(k) or {}).get("data") or {}).get("id", "").replace("solana_", "")


class Run:
    def __init__(self):
        self.steps: list[dict] = []

    def step(self, title, tool, endpoint, at, ok, lines, ms, meaning="", data=None) -> dict:
        s = {"type": "step", "n": len(self.steps) + 1, "title": title, "tool": tool, "endpoint": endpoint, "at": at,
             "ok": ok, "lines": lines, "meaning": meaning, "ms": ms, "data": data or {}}
        self.steps.append(s)
        return s


class Flags:
    """Rule hits. Each category scores the max points of its flags; critical flags force Avoid."""

    def __init__(self):
        self.items: list[dict] = []

    def add(self, cat: str, sev: str, pts: int, text: str, step: int, critical: bool = False):
        self.items.append({"cat": cat, "sev": sev, "pts": pts, "text": text, "step": step, "critical": critical})

    def verdict(self):
        cats = []
        total = 0
        for cat in CATS:
            fl = [f for f in self.items if f["cat"] == cat and f["sev"] != "info"]
            pts = max([f["pts"] for f in fl], default=0)
            total += pts
            worst = "bad" if any(f["sev"] == "bad" for f in fl) else "warn" if any(f["sev"] == "warn" for f in fl) else "ok"
            if not fl:
                worst = "na"
            cats.append({"cat": cat, "status": worst, "pts": pts, "flags": fl})
        crit = [f for f in self.items if f["critical"]]
        if crit or total >= 6:
            label = "Avoid"
        elif total >= 2:
            label = "Careful"
        else:
            label = "Looks OK"
        return label, total, cats, crit


async def resolve(c: httpx.AsyncClient, q: str):
    q = q.strip()
    if MINT_RE.match(q):
        return q, None
    sym = q.upper().lstrip("$")
    for p in PRESETS:
        if p["symbol"] == sym:
            return p["mint"], ("preset", "built-in preset list", now_iso(), f"{sym} is a preset: {p['mint']}")
    j, at, ep = await cg(c, "/onchain/search/pools", {"query": sym, "network": "solana"})
    best, best_v = None, -1.0
    for it in j.get("data", []) or []:
        a = it.get("attributes", {})
        base = (a.get("name") or "").split("/")[0].strip().upper().lstrip("$")
        v = fnum((a.get("volume_usd") or {}).get("h24")) or 0
        if base == sym and v > best_v:
            best, best_v = rel_id(it, "base_token"), v
    return best, ("search", ep, at, f"the Solana pool with base symbol {sym} that has the highest 24h volume ({usd(best_v)}). Tickers are not unique, so check the mint")


def analyse_pools(mint: str, pools_json: dict):
    good, dropped_quote, dropped_fake = [], [], []
    for it in pools_json.get("data", []) or []:
        a = it.get("attributes", {})
        base, quote = rel_id(it, "base_token"), rel_id(it, "quote_token")
        other = quote if base == mint else base
        res = fnum(a.get("reserve_in_usd")) or 0
        vol = fnum((a.get("volume_usd") or {}).get("h24")) or 0
        created = parse_ts(a.get("pool_created_at"))
        p = {"addr": a.get("address"), "name": a.get("name"), "dex": rel_id(it, "dex"), "other": QUOTES.get(other, short(other)),
             "reserve": res, "vol24": vol, "age_h": (datetime.now(timezone.utc) - created).total_seconds() / 3600 if created else None,
             "created": a.get("pool_created_at")}
        if other not in QUOTES:
            dropped_quote.append(p)
        elif res > RESERVE_VOL_MAX * vol:
            dropped_fake.append(p)
        else:
            good.append(p)
    good.sort(key=lambda p: -p["reserve"])
    return good, dropped_quote, dropped_fake


def analyse_trades(trades_json: dict, pool_addrs: set[str]):
    buys = sells = 0
    bv = sv = 0.0
    wallets: dict[str, float] = {}
    ts, anomalous, skipped = [], 0, 0
    for t in trades_json.get("data", []) or []:
        a = t.get("attributes", {})
        if a.get("pool_address") not in pool_addrs:
            skipped += 1
            continue
        v = fnum(a.get("volume_in_usd")) or 0
        if a.get("is_anomalous"):
            anomalous += 1
        if a.get("block_timestamp"):
            ts.append(a["block_timestamp"])
        if a.get("kind") == "buy":
            buys += 1; bv += v
        elif a.get("kind") == "sell":
            sells += 1; sv += v
            w = a.get("tx_from_address") or "?"
            wallets[w] = wallets.get(w, 0) + v
    top_w = max(wallets.items(), key=lambda kv: kv[1]) if wallets else None
    return {"buys": buys, "sells": sells, "bv": bv, "sv": sv, "n": buys + sells, "start": min(ts) if ts else None, "end": max(ts) if ts else None,
            "top_w": top_w[0] if top_w else None, "top_w_v": top_w[1] if top_w else 0, "anomalous": anomalous, "skipped": skipped}


async def agent(q: str):
    run = Run()
    fl = Flags()
    async with httpx.AsyncClient(timeout=25) as c:
        # 0. resolve --------------------------------------------------------------
        t0 = time.time()
        mint, how = await resolve(c, q)
        if not mint:
            yield run.step("Resolve token", "onchain search", how[1] if how else "-", how[2] if how else now_iso(), False,
                           [f"No Solana pool found for '{q}'. Paste a mint address instead."], int((time.time() - t0) * 1000))
            yield {"type": "error", "message": f"Could not resolve '{q}' to a Solana token."}
            return
        if how:
            yield run.step("Resolve ticker", "onchain search", how[1], how[2], True, [f"'{q}' -> mint {mint}", f"Why: {how[3]}"],
                           int((time.time() - t0) * 1000), "The rest of the investigation is about this exact mint.")
        # start the independent tool calls together; steps are emitted in plan order below
        t_info = asyncio.create_task(cg(c, f"/onchain/networks/solana/tokens/{mint}/info"))
        t_rpc = asyncio.create_task(rpc(c, "getAccountInfo", [mint, {"encoding": "jsonParsed"}]))
        t_hold = asyncio.create_task(cg(c, f"/onchain/networks/solana/tokens/{mint}/top_holders", {"holders": 20}))
        t_pools = asyncio.create_task(cg(c, f"/onchain/networks/solana/tokens/{mint}/pools", {"sort": "h24_volume_usd_desc"}))
        t_trades = asyncio.create_task(cg(c, f"/onchain/networks/solana/tokens/{mint}/trades", ttl=120))

        # 1. token info + security ------------------------------------------------
        t0 = time.time()
        info, at, ep = await t_info
        ia = (info.get("data") or {}).get("attributes") or {}
        if not ia:
            yield run.step("Token security info", "onchain token info", ep, at, False,
                           [f"CoinGecko has no Solana token record for {mint} (HTTP {info.get('_status')})."], int((time.time() - t0) * 1000),
                           "Without an indexed token there is nothing to verify. Treat it as unverified.")
            yield {"type": "error", "message": "CoinGecko has no onchain data for this mint."}
            return
        sym, name = ia.get("symbol") or "?", ia.get("name") or "?"
        ma, fa, hp = ia.get("mint_authority"), ia.get("freeze_authority"), ia.get("is_honeypot")
        gts, gtv = fnum(ia.get("gt_score")), ia.get("gt_verified")
        hold = ia.get("holders") or {}
        dist = hold.get("distribution_percentage") or {}
        dev = fnum(ia.get("developer_holding_percentage"))
        S1 = run.step("Token security info", "onchain token info", ep, at, True, [
            f"{name} ({sym}) · decimals {ia.get('decimals')} · CoinGecko coin id: {ia.get('coingecko_coin_id') or 'none (onchain-only token)'}",
            f"Mint authority: {ma} · Freeze authority: {fa} · Honeypot flag: {hp}",
            f"GeckoTerminal trust score {gts:.0f}/100 · verified: {gtv}" if gts is not None else "GeckoTerminal trust score: n/a",
            f"Holders: {hold.get('count'):,}" if hold.get("count") else "Holders: n/a",
        ], int((time.time() - t0) * 1000),
            "A live mint authority lets the creator print more supply. A live freeze authority lets them freeze your wallet. Both are classic rug levers.",
            {"symbol": sym, "name": name, "mint": mint, "image": ia.get("image_url"), "gt_score": gts})
        yield S1
        n1 = S1["n"]
        if hp == "yes":
            fl.add("Security", "bad", 3, "CoinGecko flags this token as a honeypot (buyers cannot sell)", n1, critical=True)
        if ma == "yes":
            fl.add("Security", "bad", 3, "Mint authority is still live, so the creator can create more supply", n1)
        if fa == "yes":
            fl.add("Security", "bad", 2, "Freeze authority is still live, so the creator can freeze holders", n1)
        if gts is not None:
            if gts < 30:
                fl.add("Security", "bad", 2, f"GeckoTerminal trust score is very low ({gts:.0f}/100)", n1)
            elif gts < 60:
                fl.add("Security", "warn", 1, f"GeckoTerminal trust score is middling ({gts:.0f}/100)", n1)
        if ma == "no" and fa == "no" and hp != "yes" and not any(f["cat"] == "Security" for f in fl.items):
            fl.add("Security", "ok", 0, f"Mint and freeze authorities are both revoked{f', trust score {gts:.0f}/100' if gts is not None else ''}", n1)
        if dev is not None:
            if dev >= 20:
                fl.add("Holders", "bad", 2, f"The deployer wallet still holds {dev:.1f}% of supply", n1)
            elif dev >= 5:
                fl.add("Holders", "warn", 1, f"The deployer wallet still holds {dev:.1f}% of supply", n1)
        if hold.get("count") is not None and hold["count"] < 300:
            fl.add("Holders", "warn", 1, f"Only {hold['count']:,} holders in total", n1)

        # 2. Solana RPC cross-check -------------------------------------------------
        t0 = time.time()
        acc, at, host = await t_rpc
        val = (acc or {}).get("value") or {}
        parsed = ((val.get("data") or {}).get("parsed") or {})
        pinfo = parsed.get("info") or {}
        supply = None
        if parsed.get("type") == "mint":
            prog = val.get("owner", "")
            t22 = prog.startswith("TokenzQd")
            r_ma, r_fa = pinfo.get("mintAuthority"), pinfo.get("freezeAuthority")
            dec = pinfo.get("decimals") or 0
            supply = (fnum(pinfo.get("supply")) or 0) / (10 ** dec)
            exts = [e.get("extension") for e in (pinfo.get("extensions") or [])]
            lines = [f"Mint account owner: {'Token-2022 program' if t22 else 'classic SPL Token program'}",
                     f"Onchain mint authority: {short(r_ma) if r_ma else 'none (revoked)'} · freeze authority: {short(r_fa) if r_fa else 'none (revoked)'}",
                     f"Onchain supply: {supply:,.0f}"]
            if exts:
                lines.append("Token-2022 extensions: " + ", ".join(exts))
            meaning = "Solana itself is the source of truth for authorities. If CoinGecko and the chain disagree, trust the chain and be careful."
            S2 = run.step("Solana RPC: read the mint account", "Solana RPC getAccountInfo", f"getAccountInfo({short(mint)}) @ {host}", at, True, lines,
                          int((time.time() - t0) * 1000), meaning, {"supply": supply})
            n2 = S2["n"]
            live_ma, live_fa = bool(r_ma), bool(r_fa)
            agree = (live_ma == (ma == "yes") if ma in ("yes", "no") else True) and (live_fa == (fa == "yes") if fa in ("yes", "no") else True)
            if not agree:
                fl.add("Chain check", "bad", 2, f"CoinGecko says mint/freeze authority = {ma}/{fa}, but the chain says {'live' if live_ma else 'revoked'}/{'live' if live_fa else 'revoked'}", n2)
                if live_ma and ma != "yes":
                    fl.add("Security", "bad", 3, "Mint authority is live onchain (CoinGecko's field is out of date)", n2)
                if live_fa and fa != "yes":
                    fl.add("Security", "bad", 2, "Freeze authority is live onchain (CoinGecko's field is out of date)", n2)
            else:
                fl.add("Chain check", "ok", 0, "Mint and freeze authorities match between CoinGecko and the Solana mint account", n2)
            if "permanentDelegate" in exts:
                fl.add("Security", "bad", 3, "Token-2022 permanent delegate: someone can move or burn tokens from any holder", n2)
            if "nonTransferable" in exts:
                fl.add("Security", "bad", 3, "Token-2022 non-transferable token: it cannot be sent or sold", n2, critical=True)
            if "transferFeeConfig" in exts:
                fl.add("Security", "warn", 1, "Token-2022 transfer fee extension: part of every transfer can be taken as a fee", n2)
            yield S2
        else:
            S2 = run.step("Solana RPC: read the mint account", "Solana RPC getAccountInfo", f"getAccountInfo({short(mint)})", at, False,
                          [f"Could not read a parsed mint account ({host})."], int((time.time() - t0) * 1000),
                          "The onchain cross-check is skipped, so the authorities rest on CoinGecko alone.")
            fl.add("Chain check", "warn", 1, "Could not verify the mint account onchain (RPC unavailable or not a mint)", S2["n"])
            yield S2

        # 3. top holders -------------------------------------------------------------
        t0 = time.time()
        th, at, ep = await t_hold
        hl = (((th.get("data") or {}).get("attributes") or {}).get("holders")) or []
        top1 = top10 = None
        if hl:
            pcts = [fnum(h.get("percentage")) or 0 for h in hl]
            top1, top5, top10 = pcts[0], sum(pcts[:5]), sum(pcts[:10])
            labelled = [h for h in hl[:10] if h.get("label")]
            lines = [f"Largest holder {top1:.1f}% · top 5 {top5:.1f}% · top 10 {top10:.1f}% of supply",
                     f"Rank 1: {short(hl[0]['address'])} holds {usd(fnum(hl[0].get('value')))}" + (f" ({hl[0]['label']})" if hl[0].get("label") else " (no label)")]
            if labelled:
                lines.append(f"{len(labelled)} of the top 10 carry a label: " + ", ".join(sorted({h['label'] for h in labelled})[:3]))
            meaning = "Concentrated supply can be dumped on buyers. But the list cannot tell a treasury or vesting wallet from a whale, so I weigh it, not treat it as proof."
            S3 = run.step("Holder concentration", "onchain top holders (Analyst plan)", ep, at, True, lines, int((time.time() - t0) * 1000), meaning,
                          {"top1": top1, "top5": top5, "top10": top10})
            n3 = S3["n"]
            if top1 >= 40:
                fl.add("Holders", "bad", 3, f"One wallet holds {top1:.1f}% of supply", n3)
            elif top1 >= 20:
                fl.add("Holders", "warn", 1, f"The largest wallet holds {top1:.1f}% of supply", n3)
            if top10 >= 90:
                fl.add("Holders", "bad", 3, f"The top 10 wallets hold {top10:.1f}% of supply", n3)
            elif top10 >= 70:
                fl.add("Holders", "warn", 2, f"The top 10 wallets hold {top10:.1f}% of supply", n3)
            elif top10 >= 50:
                fl.add("Holders", "warn", 1, f"The top 10 wallets hold {top10:.1f}% of supply", n3)
            if not any(f["cat"] == "Holders" and f["sev"] != "ok" for f in fl.items):
                fl.add("Holders", "ok", 0, f"Supply is reasonably spread: top 10 wallets hold {top10:.1f}%, the largest {top1:.1f}%", n3)
            amt = fnum(hl[0].get("amount"))
            if supply and amt:
                calc = 100 * amt / supply
                if abs(calc - top1) <= 2:
                    fl.add("Chain check", "ok", 0, f"Largest holder's {top1:.1f}% share matches amount ÷ onchain supply ({calc:.1f}%)", n3)
                else:
                    fl.add("Chain check", "warn", 1, f"Largest holder's share is {top1:.1f}% at CoinGecko but {calc:.1f}% against onchain supply", n3)
            yield S3
        else:
            S3 = run.step("Holder concentration", "onchain top holders (Analyst plan)", ep, at, False,
                          [f"No holder list returned (HTTP {th.get('_status') or 200}). New or tiny tokens may not be indexed yet."],
                          int((time.time() - t0) * 1000), "I could not measure concentration, so it counts as an unknown, not as a pass.")
            t10 = fnum(dist.get("top_10"))
            if t10 is not None:
                top10 = t10
                fl.add("Holders", "warn" if t10 >= 50 else "ok", 1 if t10 >= 50 else 0, f"Top 10 wallets hold {t10:.1f}% (from the token info distribution)", n1)
            else:
                fl.add("Holders", "warn", 1, "Holder concentration is unknown (no holder list indexed)", S3["n"])
            yield S3

        # 4. pools: liquidity, volume, age with spam filter -------------------------------
        t0 = time.time()
        pj, at, ep = await t_pools
        good, d_quote, d_fake = analyse_pools(mint, pj)
        n_all = len(good) + len(d_quote) + len(d_fake)
        liq = sum(p["reserve"] for p in good)
        vol = sum(p["vol24"] for p in good)
        oldest = max([p["age_h"] for p in good if p["age_h"] is not None], default=None)
        old_pool = next((p for p in good if p["age_h"] == oldest), None) if oldest is not None else None
        lines = [f"{n_all} pools returned · {len(good)} counted · {len(d_quote)} dropped (not paired with SOL/USDC/USDT) · {len(d_fake)} dropped (reserve over {RESERVE_VOL_MAX}× their 24h volume)"]
        if d_fake:
            e = max(d_fake, key=lambda p: p["reserve"])
            lines.append(f"Dropped as fake-looking: {e['name']} on {e['dex']}, reserve {usd(e['reserve'])} vs 24h volume {usd(e['vol24'])}")
        if good:
            m = good[0]
            lines.append(f"Real liquidity {usd(liq)} · real 24h volume {usd(vol)} · main pool {m['name']} on {m['dex']} ({usd(m['reserve'])})")
            lines.append(f"Oldest counted pool: {age_text(oldest)} old (created {old_pool['created'] if old_pool else 'n/a'})")
        else:
            lines.append("No pool survived the filter, so there is no verified place to sell.")
        S4 = run.step("Pools: liquidity, volume, age (spam filtered)", "onchain token pools", ep, at, bool(good), lines, int((time.time() - t0) * 1000),
                      "Only SOL/USDC/USDT pairs count, and a pool with absurd reserves for its volume is treated as fake. This is how $5B of fake 'liquidity' on a junk token gets ignored.",
                      {"liq": liq, "vol": vol, "pools": len(good), "dropped": len(d_quote) + len(d_fake)})
        yield S4
        n4 = S4["n"]
        if not good:
            fl.add("Liquidity", "bad", 3, "No real pool (SOL/USDC/USDT pair with plausible reserves) was found, so there is no verified way to sell", n4, critical=True)
        else:
            if liq < 5_000:
                fl.add("Liquidity", "bad", 3, f"Real liquidity is only {usd(liq)}, too thin to exit even a small position", n4, critical=True)
            elif liq < 25_000:
                fl.add("Liquidity", "bad", 3, f"Real liquidity is only {usd(liq)}", n4)
            elif liq < 100_000:
                fl.add("Liquidity", "warn", 2, f"Real liquidity is thin at {usd(liq)}", n4)
            elif liq < 250_000:
                fl.add("Liquidity", "warn", 1, f"Real liquidity is modest at {usd(liq)}", n4)
            else:
                fl.add("Liquidity", "ok", 0, f"Real liquidity is {usd(liq)} across {len(good)} pool(s), 24h volume {usd(vol)}", n4)
            if liq > 0 and vol / liq > 20:
                fl.add("Liquidity", "warn", 1, f"24h volume is {vol/liq:.0f}× the liquidity, which can mean churn or wash trading", n4)
            if oldest is not None:
                if oldest < 6:
                    fl.add("Age", "bad", 3, f"The oldest real pool is only {age_text(oldest)} old", n4)
                elif oldest < 24:
                    fl.add("Age", "bad", 2, f"The oldest real pool is only {age_text(oldest)} old", n4)
                elif oldest < 24 * 7:
                    fl.add("Age", "warn", 1, f"The oldest real pool is {age_text(oldest)} old, under a week", n4)
                else:
                    fl.add("Age", "ok", 0, f"Trading for {age_text(oldest)}", n4)
        if d_fake:
            e = max(d_fake, key=lambda p: p["reserve"])
            fl.add("Liquidity", "info", 0, f"Ignored {len(d_fake)} fake-looking pool(s), e.g. {e['name']} showing {usd(e['reserve'])} of reserve on {usd(e['vol24'])} of volume", n4)

        # 5. recent trades ----------------------------------------------------------------------
        t0 = time.time()
        tj, at, ep = await t_trades
        tr = analyse_trades(tj, {p["addr"] for p in good})
        sshare = None
        if tr["n"] >= 5:
            tot = tr["bv"] + tr["sv"]
            sshare = 100 * tr["sv"] / tot if tot else 0
            a, b = parse_ts(tr["start"]), parse_ts(tr["end"])
            span = ("under 1 min" if (b - a).total_seconds() < 60 else f"{(b - a).total_seconds() / 60:.0f} min") if a and b else "n/a"
            lines = [f"Last {tr['n']} trades in counted pools ({span}, {tr['start']} to {tr['end']}): {tr['buys']} buys, {tr['sells']} sells",
                     f"Buy volume {usd(tr['bv'])} · sell volume {usd(tr['sv'])} · sells are {sshare:.0f}% of dollar flow"]
            if tr["top_w"] and tr["sv"] > 0:
                lines.append(f"Biggest seller {short(tr['top_w'])} sold {usd(tr['top_w_v'])} = {100*tr['top_w_v']/tr['sv']:.0f}% of sell volume")
            S5 = run.step("Recent sell pressure", "onchain token trades", ep, at, True, lines, int((time.time() - t0) * 1000),
                          "Heavy selling right now, or one wallet doing most of it, is how a rug often looks from the outside. A short window is a snapshot, not a trend.",
                          {"buys": tr["buys"], "sells": tr["sells"], "sshare": sshare})
            n5 = S5["n"]
            # selling only matters if it is big next to the liquidity that has to absorb it
            rel = tr["sv"] / liq if liq else 1.0
            lines.append(f"Sell volume is {100*rel:.1f}% of real liquidity" + ("" if rel >= 0.02 else " (under 2%, so it is not moving the pool)"))
            if sshare >= 65 and rel >= 0.02:
                fl.add("Trading", "bad" if sshare >= 80 else "warn", 2 if sshare >= 80 else 1,
                       f"Sells are {sshare:.0f}% of dollar flow in the last {tr['n']} trades ({usd(tr['sv'])}, {100*rel:.1f}% of liquidity)", n5)
            elif sshare >= 65:
                fl.add("Trading", "info", 0, f"Sells are {sshare:.0f}% of dollar flow, but only {usd(tr['sv'])} ({100*rel:.1f}% of liquidity), so it is not moving the pool", n5)
            if tr["top_w"] and tr["sv"] >= 1000 and tr["top_w_v"] / tr["sv"] >= 0.4 and sshare >= 50 and rel >= 0.02:
                fl.add("Trading", "warn", 1, f"One wallet ({short(tr['top_w'])}) made {100*tr['top_w_v']/tr['sv']:.0f}% of recent sell volume ({usd(tr['top_w_v'])})", n5)
            if not any(f["cat"] == "Trading" and f["sev"] != "info" for f in fl.items):
                fl.add("Trading", "ok", 0, (f"Flow looks balanced: {tr['buys']} buys vs {tr['sells']} sells, sells are {sshare:.0f}% of dollars" if sshare < 65
                       else f"Sells lead the flow ({sshare:.0f}%) but are small next to the liquidity ({100*rel:.1f}%)"), n5)
            yield S5
        else:
            S5 = run.step("Recent sell pressure", "onchain token trades", ep, at, bool(tj.get("data")),
                          [f"Only {tr['n']} recent trade(s) in counted pools (HTTP {tj.get('_status') or 200})."], int((time.time() - t0) * 1000),
                          "Too little trading to read the buy/sell balance. Thin trading is itself a reason to be careful.")
            fl.add("Trading", "warn", 1, f"Almost no recent trading ({tr['n']} trades in counted pools), so sell pressure cannot be read", S5["n"])
            yield S5

        # 6. verdict ------------------------------------------------------------------------------
        label, total, cats, crit = fl.verdict()
        bad = [f for f in fl.items if f["sev"] == "bad"]
        warn = [f for f in fl.items if f["sev"] == "warn"]
        okf = [f for f in fl.items if f["sev"] == "ok"]
        info_f = [f for f in fl.items if f["sev"] == "info"]
        why = sorted(bad, key=lambda f: -f["pts"]) + sorted(warn, key=lambda f: -f["pts"])
        if label == "Looks OK":
            summary = f"No check crossed a danger line. Score {total} (0-1 is Looks OK)."
        elif label == "Careful":
            summary = f"Some checks raised caution. Score {total} (2-5 is Careful)."
        else:
            summary = ("A critical check failed, so the verdict is Avoid." if crit else f"Several checks failed together. Score {total} (6 or more is Avoid).")
        S6 = run.step("Apply the rules and write the verdict", "rule engine", "no network call", now_iso(), True,
                      [f"{len(bad)} red flags · {len(warn)} cautions · {len(okf)} passed checks", f"Score {total} (Looks OK 0-1 · Careful 2-5 · Avoid 6+ or any critical flag)"],
                      0, "Each category counts its worst flag. Points add up. Any critical flag forces Avoid. No model writes the text.")
        yield S6
        yield {"type": "verdict", "verdict": label, "score": total, "summary": summary, "token": {"symbol": sym, "name": name, "mint": mint, "image": ia.get("image_url")},
               "why": why, "passed": okf, "notes": info_f, "cats": cats,
               "facts": {"liquidity": liq, "volume24": vol, "pools_counted": len(good), "pools_dropped": len(d_quote) + len(d_fake), "oldest_age_h": oldest,
                         "top1": top1, "top10": top10, "mint_authority": ma, "freeze_authority": fa, "sell_share": sshare,
                         "trades": tr["n"], "buys": tr["buys"], "sells": tr["sells"], "holders": hold.get("count"), "gt_score": gts},
               "ran_at": now_iso(), "steps": len(run.steps)}


async def run_cached(q: str):
    key = "run:" + q.strip().upper()
    hit = cached(key, TTL)
    if hit:
        for ev in hit:
            yield ev
        return
    events = []
    async for ev in agent(q):
        events.append(ev)
        yield ev
    if events and events[-1].get("type") == "verdict":
        put(key, events)


@app.get("/api/run")
async def run_ep(q: str = Query(..., min_length=2, max_length=60)):
    if not KEY:
        return JSONResponse({"error": "key_not_configured", "message": "COINGECKO_API_KEY is not set on the server."}, status_code=503)

    async def gen():
        try:
            async for ev in run_cached(q):
                yield json.dumps(ev) + "\n"
        except Exception as e:  # noqa: BLE001
            yield json.dumps({"type": "error", "message": f"Agent failed ({type(e).__name__})."}) + "\n"

    return StreamingResponse(gen(), media_type="application/x-ndjson", headers={"cache-control": "no-store", "x-accel-buffering": "no"})


async def _pool_list(path: str, params: dict, ck: str):
    hit = cached(ck, TTL)
    if hit:
        return hit
    async with httpx.AsyncClient(timeout=25) as c:
        j, at, ep = await cg(c, path, params, ttl=60)
    toks = {t["id"].replace("solana_", ""): t.get("attributes", {}) for t in j.get("included", []) or [] if t.get("type") == "token"}
    seen, out = set(), []
    for it in j.get("data", []) or []:
        a = it.get("attributes", {})
        mint, quote = rel_id(it, "base_token"), rel_id(it, "quote_token")
        res, v = fnum(a.get("reserve_in_usd")) or 0, fnum((a.get("volume_usd") or {}).get("h24")) or 0
        if mint in seen or quote not in QUOTES or mint in QUOTES or res < 1000 or res > RESERVE_VOL_MAX * v:
            continue
        seen.add(mint)
        out.append({"mint": mint, "symbol": toks.get(mint, {}).get("symbol") or (a.get("name") or "?").split("/")[0].strip(), "reserve": res,
                    "vol24": v, "created": a.get("pool_created_at")})
    return put(ck, {"items": out[:8], "endpoint": ep, "at": at})


@app.get("/api/examples")
async def examples():
    if not KEY:
        return JSONResponse({"error": "key_not_configured"}, status_code=503)
    new = await _pool_list("/onchain/networks/solana/new_pools", {"include": "base_token", "page": 1}, "new")
    trend = await _pool_list("/onchain/networks/solana/trending_pools", {"duration": "24h", "include": "base_token", "page": 1}, "trend")
    return {"presets": PRESETS, "new": new, "trending": trend}


@app.get("/api/health")
async def health(check: int = 0):
    out = {"ok": True, "key_configured": bool(KEY), "engine": "rule-based"}
    if check and KEY:
        async with httpx.AsyncClient(timeout=15) as c:
            r = await c.get(API + "/ping", headers={"x-cg-pro-api-key": KEY})
        err = {}
        try:
            err = (r.json().get("status") or {})
        except Exception:  # noqa: BLE001
            pass
        out["upstream"] = {"status": r.status_code, "error_code": err.get("error_code")}
    return out


@app.get("/")
async def index():
    return FileResponse(ROOT / "static" / "index.html")


app.mount("/static", StaticFiles(directory=ROOT / "static"), name="static")
