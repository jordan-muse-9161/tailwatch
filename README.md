# 🦎 TailWatch — Solana Long-Tail Token Risk Agent

**One-line value:** before you ape into a small-cap Solana token, TailWatch fuses
CoinGecko market data with Solana on-chain facts into one transparent 0–100 risk
score, a plain-English verdict, and a watchlist monitor that alerts when a token
gets riskier.

Built for the **Long Tail: AI Agents with CoinGecko Data** hackathon
(Superteam Earn × CoinGecko), AI Agents track.

The problem it solves: long-tail Solana tokens are where people get rugged —
thin liquidity, one venue, mint authority still active, top wallets holding
most of the supply. That evidence exists, but it is scattered across
CoinGecko tickers and Solana RPC. TailWatch's agent collects it, scores it
with fully explained rules (no black box), decides **Avoid / Watch / OK to
research further**, and keeps watching your list for risk jumps.

## Screenshots

| Risk report | Watchlist monitor + web UI |
|---|---|
| ![Risk report](screenshots/01-risk-report.svg) | ![Watchlist](screenshots/02-watchlist-and-ui.svg) |

> Screenshot note: these SVGs are generated from a real agent run by
> `python3 make_screenshots.py` (demo data, labelled as such). Before final
> submission, replace/augment with PNG captures of the live web UI
> (`python3 app.py`) analysing a real mint. A standalone HTML report sample is
> at `screenshots/demo-report.html`.

## Quick start (zero dependencies)

Requires Python 3.9+. Nothing to install.

```bash
git clone <this-repo> && cd long-tail-agent

# 1) Offline demo — bundled sample data, clearly labelled DEMO DATA
python3 agent.py --demo

# 2) Live analysis of a real Solana token by mint address
python3 agent.py --mint DezXAZ8z7PnrnRJjz3wXBoRgixCa6xjnB7YaB1pPB263   # BONK
python3 agent.py --coin-id bonk --json                                  # machine-readable
python3 agent.py --mint <MINT> --html report.html                       # HTML report

# 3) Web UI
python3 app.py            # http://127.0.0.1:8765  (PORT env var respected)

# 4) Watchlist monitor agent — polls and alerts on risk jumps >= 10 points
python3 agent.py --watch <MINT1>,<MINT2> --interval 300

# 5) Tests (fully offline, mocked HTTP)
python3 -m unittest discover -s tests -v
```

### Setup with a CoinGecko API key (recommended)

The agent runs without a key on CoinGecko's public endpoint (lower rate
limits; ticker trust scores may be absent, in which case that factor gets
neutral points and says so). For the hackathon's Analyst plan:

```bash
cp .env.example .env      # then fill in COINGECKO_API_KEY — never commit .env
export COINGECKO_API_KEY=<your key>
export COINGECKO_API_PLAN=demo   # or "pro" for a Pro key
python3 agent.py --mint <MINT>
```

The key is read from the environment only, sent as the
`x-cg-demo-api-key` / `x-cg-pro-api-key` header (never in a URL), and never
written to disk, logs, or reports. `.gitignore` excludes `.env`.

Optional: `SOLANA_RPC_URL` to use your own Solana RPC (e.g. a free Helius
endpoint). The default public RPC rate-limits `getTokenLargestAccounts`
(HTTP 429), so holder concentration may show as "unavailable" — the agent
degrades gracefully and never invents the number.

## How CoinGecko API is used

CoinGecko is the core of the agent — remove it and there is no product:

| Endpoint | What the agent does with it |
|---|---|
| `GET /coins/solana/contract/{mint}` | Resolve a Solana mint to the token; price, market cap, FDV, 24h volume, 24h/7d change, and the full ticker list |
| `GET /coins/{id}` | Same, when starting from a CoinGecko coin id |
| `GET /coins/{id}/market_chart?vs_currency=usd&days=7` | 7-day price series → hourly log-return volatility factor |

From the ticker list the agent derives the liquidity picture judges care
about: number of venues, tightest bid/ask spread, volume-vs-market-cap
ratio, and the share of volume on green-trust-score venues. Every output
surface (CLI, JSON, HTML, web UI) carries the attribution
*"Market data by CoinGecko"*.

**Data honesty:** if the network or key is unavailable, the agent falls back
to bundled sample data and labels every output
`DEMO DATA — bundled sample, not live`. Live and demo numbers are never mixed
or passed off as each other.

## How Solana is used

Read-only Solana JSON-RPC (no private keys, no signing, no transactions):

| RPC method | Risk signal |
|---|---|
| `getAccountInfo` (jsonParsed) on the mint | **Mint authority** still active → supply can be inflated. **Freeze authority** active → token accounts can be frozen. Both are hard alerts. |
| `getTokenSupply` | True on-chain supply (denominator for concentration) |
| `getTokenLargestAccounts` | Top-10 token accounts' share of supply → holder concentration |

This is the part market data alone cannot tell you: a token can look liquid
on CoinGecko while one wallet can still mint or freeze it on Solana.

## The agent's decision logic

A transparent 100-point risk score; every point is printed with its evidence:

| Factor | Max | Inputs |
|---|---:|---|
| Market cap size | 20 | CoinGecko market cap bands |
| Liquidity | 25 | Volume/MC ratio, venue count, best spread |
| Volatility | 15 | 7d volatility, 24h move shock |
| Dilution | 10 | FDV / market cap |
| Venue trust | 10 | Green-trust volume share |
| Solana on-chain | 20 | Mint/freeze authority, top-10 concentration |

Bands: `<30 LOW → OK to research further` · `30–49 MODERATE → Watch / small
size only` · `50–69 HIGH → Avoid unless you can exit fast` ·
`≥70 EXTREME → Avoid`, each with a position-size hint and explicit alerts.
The `--watch` loop re-scores your list on an interval and alerts when any
token's score jumps ≥10 points — the monitoring behaviour, not a one-shot
report.

## Project layout

```
agent.py            core agent: CoinGecko + Solana clients, risk engine,
                    CLI, text/JSON/HTML reports, watchlist loop
app.py              zero-dependency web UI (stdlib http.server)
demo_data.json      labelled sample data for offline mode
make_screenshots.py regenerates README screenshots from a real run
tests/test_agent.py 13 offline unit tests (mocked HTTP)
.env.example        configuration template (no real keys)
```

## Verified behaviour (2026-12-12)

- `python3 -m unittest discover -s tests` — 13 tests, OK (1 skipped: key-leak
  check needs a key in env).
- Live, no API key: BONK mint → `RISK 20.0/100 (LOW)`, JUP mint →
  `RISK 23.0/100 (LOW)`, both labelled `LIVE data from CoinGecko … + Solana RPC`.
- Demo: `python3 agent.py --demo` → sample token `71.0/100 (EXTREME) → Avoid`,
  labelled DEMO DATA in CLI, JSON, HTML, and web UI.
- Web UI: `/`, `/api/analyze?demo=1`, `/report?demo=1`, `/healthz` all respond.

## Limitations

- Rule-based scoring is explainable, not predictive. Not financial advice.
- Public Solana RPC rate-limits holder-concentration calls; plug in
  `SOLANA_RPC_URL` for full coverage.
- CoinGecko trust scores need an API plan that returns them; otherwise the
  factor is neutral and says so.

## License

MIT — see `LICENSE`.
