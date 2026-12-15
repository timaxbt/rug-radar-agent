# Rug Radar Agent

Paste any Solana token mint. An agent investigates it step by step with CoinGecko onchain data and a Solana RPC node, then answers with one verdict: **Looks OK**, **Careful** or **Avoid**, plus the reasons. Every reason cites the step (endpoint and UTC timestamp) it came from.

Built for the Superteam x CoinGecko **Long Tail: AI Agents with CoinGecko Data** hackathon. Data by the [CoinGecko API](https://www.coingecko.com/en/api). **Not financial advice.**

- Live app: https://rug-radar-agent.vercel.app
- Track: AI Agents. Built during the hackathon (December 2026), new repo.

## Who it is for
Someone about to buy a Solana memecoin who wants a fast, plain-language check of the obvious rug levers before they do: can the creator mint more, who holds the supply, is there real liquidity, how old is it, and is somebody dumping right now.

## What the agent does (the plan)
A fixed plan with five tool calls, then a rule engine. The browser shows each call as a visible step: tool, what it found, and what that means.

| # | Tool | Endpoint | What it checks |
|---|------|----------|----------------|
| 1 | CoinGecko token info | `/onchain/networks/solana/tokens/{mint}/info` | mint authority, freeze authority, honeypot flag, GeckoTerminal trust score, holder count, deployer share |
| 2 | Solana RPC | `getAccountInfo` (jsonParsed) on the mint | the real authorities and supply, Token-2022 extensions (permanent delegate, transfer fee, non-transferable). Cross-checked against step 1 |
| 3 | CoinGecko top holders (Analyst plan) | `/onchain/networks/solana/tokens/{mint}/top_holders?holders=20` | top 1 / 5 / 10 share of supply. Rank 1's share is re-computed from amount / onchain supply |
| 4 | CoinGecko pools | `/onchain/networks/solana/tokens/{mint}/pools?sort=h24_volume_usd_desc` | real liquidity, 24h volume, pool age |
| 5 | CoinGecko trades | `/onchain/networks/solana/tokens/{mint}/trades` | buy/sell count and dollar split, biggest seller |

Extra endpoints for the example chips: `/onchain/networks/solana/new_pools` and `/onchain/networks/solana/trending_pools`. Typing a ticker uses `/onchain/search/pools` and picks the highest-volume pool with that base symbol, so tickers are only a convenience: check the mint.

### Spam-pool filter
A pool counts only if it is paired with SOL, USDC or USDT, and its reserve is at most 1000x its 24h volume. Pools failing either test are listed in the log and ignored. (An earlier project found fake "MONERO/USDC $5.93B" pools; this stops them inflating liquidity.) Only page 1 of the token's pools (up to 20) is read.

### Rules and verdict
No LLM is used. This box had no LLM key, and a transparent rule engine is easier to audit anyway. The planner is fixed, the tools return data, rules turn data into flags, and templates write the sentences, so a number on screen is always a number a tool returned.

Each of six categories scores its **worst** flag, and the points add up:

| Category | Red (points) | Caution (points) |
|----------|--------------|------------------|
| Security | honeypot (critical), live mint authority (3), live freeze authority (2), Token-2022 permanent delegate (3), non-transferable (critical), trust score < 30 (2) | trust score < 60 (1), transfer fee extension (1) |
| Holders | one wallet >= 40% (3), top 10 >= 90% (3), deployer >= 20% (2) | top 1 >= 20% (1), top 10 >= 50% (1) or >= 70% (2), deployer >= 5% (1), < 300 holders (1) |
| Liquidity | no real pool (critical), < $5K (critical), < $25K (3) | < $100K (2), < $250K (1), 24h volume over 20x liquidity (1) |
| Age | oldest real pool < 6h (3), < 24h (2) | < 7 days (1) |
| Trading | sells >= 80% of dollar flow in the recent trades, and sell volume >= 2% of real liquidity (2) | sells >= 65% of flow and >= 2% of liquidity (1), one wallet >= 40% of sells (1), almost no trades (1). Heavy selling that is under 2% of liquidity is only noted: it does not move the pool |
| Chain check | CoinGecko and the chain disagree on authorities (2) | RPC unavailable (1), rank-1 holder share disagrees with onchain supply (1) |

**Looks OK** = 0-1 points. **Careful** = 2-5. **Avoid** = 6 or more, or any critical flag.

## Run it (judges: this works from a clean clone)
```bash
git clone https://github.com/timaxbt/rug-radar-agent && cd rug-radar-agent
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
cp .env.example .env            # put your own CoinGecko Pro key in COINGECKO_API_KEY
.venv/bin/uvicorn app.main:app --port 8821
# open http://127.0.0.1:8821 and paste a mint, e.g. JUPyiwrYJFskUPiHa7hkeR8VUtAeFoSYbKedZNsDvCN
```
The top-holders endpoint needs a CoinGecko plan that includes it (the hackathon's complimentary Analyst plan does). Without it the agent still runs and marks holder concentration as unknown. `SOLANA_RPC_URLS` can list your own RPC endpoints (comma separated).

The CoinGecko key is read from the environment on the server only. It is never sent to the browser, logged or returned. Deploys to Vercel as a FastAPI app (set `COINGECKO_API_KEY`). Health check: `/api/health` (add `?check=1` to ping CoinGecko).

## API
`GET /api/run?q=<mint or ticker>` streams newline-delimited JSON: `step` events, then one `verdict` event. Results are cached for 5 minutes.

## Screenshots
| Established token: Looks OK | Trending token: Careful | Brand-new pool: Avoid |
|---|---|---|
| ![Looks OK](docs/screenshots/01-established-looks-ok.png) | ![Careful](docs/screenshots/02-trending-careful.png) | ![Avoid](docs/screenshots/03-fresh-pool-avoid.png) |

These are real runs of the live app on 2026-12-15 (UTC) against live CoinGecko data. Verdicts change as the market moves, so run it yourself.

## Limitations (honest ones)
- It is a screen for obvious red flags, not proof of safety. A scam can pass, and a legitimate token can be flagged. **Not financial advice.**
- Top holders cannot tell a team treasury, vesting or exchange wallet from a whale, so concentration only adds caution points. It cannot catch a rug built from many linked wallets.
- Trade pressure is a snapshot of the latest trades CoinGecko returns (up to 300), not a trend. Brand-new tokens often have no holder list indexed yet; the agent says so and counts it as unknown, not as a pass.
- The pool filter reads page 1 of pools only. Pairs against other quote tokens are ignored by design.
- It does not read token metadata for impersonation (a fake token with a famous name), does not simulate a sell, and does not look at the deployer's history.
- The thresholds are judgment calls made by the author, listed above so you can disagree with them.
- Solana RPC is the public endpoint and can rate-limit; a second endpoint is tried before giving up.

## Layout
`app/main.py` (FastAPI, tools and rules) · `static/` (the UI, no build step) · `scripts/` (demo recorder, screenshots) · `docs/screenshots/`.
