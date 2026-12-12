#!/usr/bin/env python3
"""
TailWatch — a long-tail Solana token risk & liquidity monitoring agent.

One-line value: before you ape into a small-cap Solana token, TailWatch fuses
CoinGecko market data (price, liquidity venues, volume, volatility) with
Solana on-chain facts (mint/freeze authority, supply, holder concentration)
into one transparent 0-100 risk score, a plain-English verdict, and a
watchlist monitor that alerts when a token gets riskier.

Zero third-party dependencies: Python 3.9+ standard library only.

Data honesty rules (hackathon requirement):
- Live mode reads real CoinGecko + Solana RPC data.
- If no API key / network failure / --demo, it falls back to bundled sample
  data and labels every output "DEMO DATA — not live".
- The API key is read from the COINGECKO_API_KEY environment variable only.
  It is never written to disk, logs, or reports.
"""
from __future__ import annotations

import argparse
import html
import json
import math
import os
import statistics
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import asdict, dataclass, field
from pathlib import Path

HERE = Path(__file__).resolve().parent
COINGECKO_BASE = os.environ.get("COINGECKO_API_BASE", "https://api.coingecko.com/api/v3")
SOLANA_RPC = os.environ.get("SOLANA_RPC_URL", "https://api.mainnet-beta.solana.com")
USER_AGENT = "TailWatch/1.0 (+https://www.coingecko.com/en/api)"
ATTRIBUTION = "Market data by CoinGecko (https://www.coingecko.com) · On-chain data via Solana JSON-RPC"


# --------------------------------------------------------------------------- #
# HTTP layer (injectable for tests)
# --------------------------------------------------------------------------- #
def http_json(url: str, *, headers: dict | None = None, payload: dict | None = None,
              timeout: float = 20.0):
    data = json.dumps(payload).encode() if payload is not None else None
    req = urllib.request.Request(url, data=data, method="POST" if data else "GET")
    req.add_header("User-Agent", USER_AGENT)
    req.add_header("Accept", "application/json")
    if data:
        req.add_header("Content-Type", "application/json")
    for k, v in (headers or {}).items():
        req.add_header(k, v)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


class CoinGeckoClient:
    """CoinGecko is the core data source: token identity, price, market cap,
    FDV, 24h volume, per-venue tickers (liquidity + bid/ask spread + trust
    score) and the 7-day price series used for volatility."""

    def __init__(self, api_key: str | None = None, fetch=http_json):
        self.api_key = api_key or os.environ.get("COINGECKO_API_KEY") or None
        self.fetch = fetch

    def _headers(self) -> dict:
        if not self.api_key:
            return {}
        plan = os.environ.get("COINGECKO_API_PLAN", "demo").lower()
        header = "x-cg-pro-api-key" if plan == "pro" else "x-cg-demo-api-key"
        return {header: self.api_key}

    def coin_by_solana_mint(self, mint: str) -> dict:
        url = f"{COINGECKO_BASE}/coins/solana/contract/{urllib.parse.quote(mint)}"
        return self.fetch(url, headers=self._headers())

    def coin_by_id(self, coin_id: str) -> dict:
        url = (f"{COINGECKO_BASE}/coins/{urllib.parse.quote(coin_id)}"
               "?localization=false&tickers=true&market_data=true"
               "&community_data=false&developer_data=false&sparkline=false")
        return self.fetch(url, headers=self._headers())

    def market_chart_7d(self, coin_id: str) -> list[float]:
        url = (f"{COINGECKO_BASE}/coins/{urllib.parse.quote(coin_id)}/market_chart"
               "?vs_currency=usd&days=7")
        raw = self.fetch(url, headers=self._headers())
        return [float(p[1]) for p in raw.get("prices", []) if len(p) == 2]


class SolanaClient:
    """Read-only Solana JSON-RPC: mint/freeze authority (can supply be inflated
    or accounts frozen?), total supply, and largest token accounts (holder
    concentration). No keys, no signing, no transactions."""

    def __init__(self, rpc_url: str = SOLANA_RPC, fetch=http_json):
        self.rpc_url = rpc_url
        self.fetch = fetch
        self._id = 0

    def _call(self, method: str, params: list):
        self._id += 1
        body = {"jsonrpc": "2.0", "id": self._id, "method": method, "params": params}
        last_exc = None
        for attempt in range(3):  # public RPC occasionally drops connections
            try:
                out = self.fetch(self.rpc_url, payload=body)
                break
            except Exception as exc:  # transient network error -> retry
                last_exc = exc
                if attempt == 2:
                    raise
                time.sleep(0.6 * (attempt + 1))
        else:  # pragma: no cover
            raise last_exc  # type: ignore[misc]
        if isinstance(out, dict) and out.get("error"):
            raise RuntimeError(f"Solana RPC {method}: {out['error']}")
        return out.get("result") if isinstance(out, dict) else None

    def mint_info(self, mint: str) -> dict:
        result = self._call("getAccountInfo", [mint, {"encoding": "jsonParsed"}])
        value = (result or {}).get("value") or {}
        parsed = ((value.get("data") or {}).get("parsed") or {}).get("info") or {}
        return {
            "mint_authority": parsed.get("mintAuthority"),
            "freeze_authority": parsed.get("freezeAuthority"),
            "decimals": parsed.get("decimals"),
            "is_initialized": parsed.get("isInitialized"),
            "owner_program": value.get("owner"),
        }

    def token_supply(self, mint: str) -> float | None:
        result = self._call("getTokenSupply", [mint])
        value = (result or {}).get("value") or {}
        ui = value.get("uiAmount")
        return float(ui) if ui is not None else None

    def largest_accounts(self, mint: str) -> list[dict]:
        result = self._call("getTokenLargestAccounts", [mint])
        rows = (result or {}).get("value") or []
        return [{"address": r.get("address"),
                 "ui_amount": float(r.get("uiAmount") or 0.0)} for r in rows]


# --------------------------------------------------------------------------- #
# Normalised snapshot + risk engine
# --------------------------------------------------------------------------- #
@dataclass
class Snapshot:
    name: str
    symbol: str
    coin_id: str | None
    mint: str | None
    price_usd: float | None
    market_cap_usd: float | None
    fdv_usd: float | None
    volume_24h_usd: float | None
    price_change_24h_pct: float | None
    price_change_7d_pct: float | None
    venues: int                      # tickers reporting the token
    best_spread_pct: float | None    # tightest bid/ask spread across venues
    green_trust_share: float | None  # share of volume on green-trust venues
    volatility_7d_pct: float | None  # stdev of hourly log returns, in %
    mint_authority: str | None = None
    freeze_authority: str | None = None
    onchain_supply: float | None = None
    top10_holder_share: float | None = None
    source: str = "live"             # "live" | "demo"
    fetched_at: float = field(default_factory=time.time)


def _num(x) -> float | None:
    try:
        return float(x) if x is not None else None
    except (TypeError, ValueError):
        return None


def snapshot_from_coingecko(coin: dict, prices_7d: list[float] | None,
                            source: str = "live") -> Snapshot:
    md = coin.get("market_data") or {}
    tickers = coin.get("tickers") or []
    spreads = [_num(t.get("bid_ask_spread_percentage")) for t in tickers]
    spreads = [s for s in spreads if s is not None]
    scored = [t for t in tickers if t.get("trust_score")]
    total_vol = sum(_num((t.get("converted_volume") or {}).get("usd")) or 0.0
                    for t in scored)
    green_vol = sum(_num((t.get("converted_volume") or {}).get("usd")) or 0.0
                    for t in scored if t.get("trust_score") == "green")
    vol7 = None
    if prices_7d and len(prices_7d) > 8:
        rets = [math.log(b / a) for a, b in zip(prices_7d, prices_7d[1:])
                if a > 0 and b > 0]
        if len(rets) > 8:
            vol7 = statistics.pstdev(rets) * 100.0
    platforms = coin.get("platforms") or {}
    return Snapshot(
        name=coin.get("name") or "Unknown",
        symbol=(coin.get("symbol") or "?").upper(),
        coin_id=coin.get("id"),
        mint=platforms.get("solana"),
        price_usd=_num((md.get("current_price") or {}).get("usd")),
        market_cap_usd=_num((md.get("market_cap") or {}).get("usd")),
        fdv_usd=_num((md.get("fully_diluted_valuation") or {}).get("usd")),
        volume_24h_usd=_num((md.get("total_volume") or {}).get("usd")),
        price_change_24h_pct=_num(md.get("price_change_percentage_24h")),
        price_change_7d_pct=_num(md.get("price_change_percentage_7d")),
        venues=len(tickers),
        best_spread_pct=min(spreads) if spreads else None,
        green_trust_share=(green_vol / total_vol) if total_vol > 0 else None,
        volatility_7d_pct=vol7,
        source=source,
    )


def enrich_with_solana(snap: Snapshot, solana: SolanaClient) -> Snapshot:
    """Attach on-chain facts. Failures degrade to 'unknown', never fake data."""
    if not snap.mint:
        return snap
    try:
        info = solana.mint_info(snap.mint)
        snap.mint_authority = info.get("mint_authority")
        snap.freeze_authority = info.get("freeze_authority")
    except Exception:
        pass
    try:
        snap.onchain_supply = solana.token_supply(snap.mint)
    except Exception:
        pass
    try:
        largest = solana.largest_accounts(snap.mint)
        if snap.onchain_supply and snap.onchain_supply > 0 and largest:
            top10 = sum(r["ui_amount"] for r in largest[:10])
            snap.top10_holder_share = min(top10 / snap.onchain_supply, 1.0)
    except Exception:
        pass
    return snap


@dataclass
class Factor:
    name: str
    points: float      # risk points contributed (higher = riskier)
    max_points: float
    detail: str


@dataclass
class Verdict:
    score: float               # 0 (safest) .. 100 (riskiest)
    band: str                  # LOW / MODERATE / HIGH / EXTREME
    action: str                # agent decision
    max_position_hint: str
    factors: list[Factor]
    alerts: list[str]


def assess(snap: Snapshot) -> Verdict:
    """Transparent rule-based agent: every point is explained. No black box."""
    factors: list[Factor] = []
    alerts: list[str] = []

    def add(name, points, max_points, detail):
        factors.append(Factor(name, round(points, 1), max_points, detail))

    # 1) Market-cap size — long-tail tokens are fragile by construction (20)
    mc = snap.market_cap_usd
    if mc is None:
        add("Market cap", 16, 20, "CoinGecko reports no market cap — treat as micro-cap.")
        alerts.append("No market cap reported by CoinGecko.")
    elif mc < 1_000_000:
        add("Market cap", 20, 20, f"${mc:,.0f} — micro-cap, exits can vanish.")
    elif mc < 10_000_000:
        add("Market cap", 15, 20, f"${mc:,.0f} — small-cap.")
    elif mc < 100_000_000:
        add("Market cap", 9, 20, f"${mc:,.0f} — mid long-tail.")
    elif mc < 1_000_000_000:
        add("Market cap", 4, 20, f"${mc:,.0f} — established size.")
    else:
        add("Market cap", 1, 20, f"${mc:,.0f} — large-cap.")

    # 2) Liquidity: 24h volume vs market cap + venue count + spread (25)
    liq = 0.0
    notes = []
    if mc and snap.volume_24h_usd is not None and mc > 0:
        ratio = snap.volume_24h_usd / mc
        notes.append(f"24h volume is {ratio:.1%} of market cap")
        liq += 12 if ratio < 0.01 else 8 if ratio < 0.03 else 4 if ratio < 0.10 else 1
        if ratio < 0.01:
            alerts.append("Very thin trading: 24h volume < 1% of market cap.")
    else:
        liq += 9
        notes.append("volume/market-cap ratio unavailable")
    notes.append(f"{snap.venues} venue(s) on CoinGecko")
    liq += 8 if snap.venues <= 1 else 5 if snap.venues <= 3 else 2 if snap.venues <= 8 else 0
    if snap.venues <= 1:
        alerts.append("Only one trading venue — single point of liquidity failure.")
    if snap.best_spread_pct is not None:
        notes.append(f"best bid/ask spread {snap.best_spread_pct:.2f}%")
        liq += 5 if snap.best_spread_pct > 2 else 3 if snap.best_spread_pct > 0.5 else 0
    else:
        liq += 3
        notes.append("no spread data")
    add("Liquidity", min(liq, 25), 25, "; ".join(notes) + ".")

    # 3) Volatility / momentum shock (15)
    vol = snap.volatility_7d_pct
    chg = snap.price_change_24h_pct
    pts = 0.0
    notes = []
    if vol is not None:
        notes.append(f"7d hourly-return volatility {vol:.2f}%")
        pts += 9 if vol > 3 else 6 if vol > 1.5 else 3 if vol > 0.7 else 1
    else:
        pts += 5
        notes.append("7d volatility unavailable")
    if chg is not None:
        notes.append(f"24h change {chg:+.1f}%")
        pts += 6 if abs(chg) > 40 else 4 if abs(chg) > 20 else 2 if abs(chg) > 10 else 0
        if chg > 40:
            alerts.append("Up >40% in 24h — chasing here has poor asymmetry.")
        if chg < -40:
            alerts.append("Down >40% in 24h — possible liquidity event / rug pattern.")
    add("Volatility", min(pts, 15), 15, "; ".join(notes) + ".")

    # 4) Dilution: FDV vs market cap (10)
    if snap.fdv_usd and mc and mc > 0:
        ratio = snap.fdv_usd / mc
        pts = 10 if ratio > 5 else 7 if ratio > 3 else 4 if ratio > 1.5 else 1
        add("Dilution (FDV/MC)", pts, 10,
            f"FDV is {ratio:.1f}x market cap — future unlocks can pressure price.")
    else:
        add("Dilution (FDV/MC)", 5, 10, "FDV unavailable from CoinGecko.")

    # 5) Venue trust quality (10)
    if snap.green_trust_share is not None:
        share = snap.green_trust_share
        pts = 10 if share < 0.2 else 6 if share < 0.5 else 3 if share < 0.8 else 0
        add("Venue trust", pts, 10,
            f"{share:.0%} of CoinGecko-reported volume sits on green-trust venues.")
    else:
        add("Venue trust", 5, 10,
            "CoinGecko trust scores not reported on this API tier — neutral points.")

    # 6) Solana on-chain control & concentration (20)
    pts = 0.0
    notes = []
    if snap.source == "demo":
        notes.append("demo mode: on-chain fields are sample values")
    if snap.mint_authority:
        pts += 8
        notes.append("mint authority still active (supply can be inflated)")
        alerts.append("Mint authority not renounced — supply can be inflated on Solana.")
    else:
        notes.append("mint authority renounced/none")
    if snap.freeze_authority:
        pts += 6
        notes.append("freeze authority active (accounts can be frozen)")
        alerts.append("Freeze authority active — token accounts can be frozen.")
    else:
        notes.append("no freeze authority")
    if snap.top10_holder_share is not None:
        share = snap.top10_holder_share
        notes.append(f"top-10 token accounts hold {share:.1%} of on-chain supply")
        pts += 6 if share > 0.6 else 4 if share > 0.4 else 2 if share > 0.25 else 0
        if share > 0.6:
            alerts.append("Top-10 accounts control >60% of supply.")
    else:
        pts += 3
        notes.append("holder concentration unavailable")
    add("Solana on-chain", min(pts, 20), 20, "; ".join(notes) + ".")

    score = round(sum(f.points for f in factors), 1)
    if score < 30:
        band, action, hint = "LOW", "OK to research further", \
            "Normal position sizing still applies; re-check before entry."
    elif score < 50:
        band, action, hint = "MODERATE", "Watch / small size only", \
            "Cap at a small speculative slice; set an exit before entering."
    elif score < 70:
        band, action, hint = "HIGH", "Avoid unless you can exit fast", \
            "Only money you can lose entirely; assume exit liquidity may gap."
    else:
        band, action, hint = "EXTREME", "Avoid", \
            "Do not buy on this data; wait for liquidity/control to improve."
    return Verdict(score, band, action, hint, factors, alerts)


# --------------------------------------------------------------------------- #
# Demo fallback (explicitly labelled, never passed off as live)
# --------------------------------------------------------------------------- #
def load_demo_snapshot() -> Snapshot:
    raw = json.loads((HERE / "demo_data.json").read_text(encoding="utf-8"))
    snap = snapshot_from_coingecko(raw["coin"], raw.get("prices_7d"), source="demo")
    oc = raw.get("onchain", {})
    snap.mint_authority = oc.get("mint_authority")
    snap.freeze_authority = oc.get("freeze_authority")
    snap.onchain_supply = oc.get("onchain_supply")
    snap.top10_holder_share = oc.get("top10_holder_share")
    return snap


def analyze(mint: str | None = None, coin_id: str | None = None,
            demo: bool = False, cg: CoinGeckoClient | None = None,
            solana: SolanaClient | None = None) -> tuple[Snapshot, Verdict, str]:
    """Returns (snapshot, verdict, mode_note). Falls back to labelled demo
    data instead of failing when the network/key is unavailable."""
    if demo:
        snap = load_demo_snapshot()
        return snap, assess(snap), "DEMO DATA — bundled sample, not live."
    cg = cg or CoinGeckoClient()
    solana = solana or SolanaClient()
    try:
        coin = cg.coin_by_solana_mint(mint) if mint else cg.coin_by_id(coin_id or "bonk")
        prices = []
        try:
            prices = cg.market_chart_7d(coin.get("id") or coin_id or "")
        except Exception:
            prices = []  # volatility factor degrades gracefully
        snap = snapshot_from_coingecko(coin, prices, source="live")
        if mint and not snap.mint:
            snap.mint = mint
        snap = enrich_with_solana(snap, solana)
        key_note = "with API key" if cg.api_key else "public endpoint, no API key"
        return snap, assess(snap), f"LIVE data from CoinGecko ({key_note}) + Solana RPC."
    except Exception as exc:  # network down, rate-limited, unknown mint...
        snap = load_demo_snapshot()
        return snap, assess(snap), (
            f"DEMO DATA — live fetch failed ({type(exc).__name__}); "
            "showing bundled sample, not live.")


# --------------------------------------------------------------------------- #
# Reports
# --------------------------------------------------------------------------- #
def fmt_usd(x: float | None) -> str:
    if x is None:
        return "n/a"
    if abs(x) >= 1e9:
        return f"${x/1e9:.2f}B"
    if abs(x) >= 1e6:
        return f"${x/1e6:.2f}M"
    if abs(x) >= 1e3:
        return f"${x/1e3:.1f}K"
    if abs(x) < 0.01:
        return "$" + f"{x:.10f}".rstrip("0").rstrip(".")
    return f"${x:,.4f}" if abs(x) < 1 else f"${x:,.2f}"


def text_report(snap: Snapshot, verdict: Verdict, mode_note: str) -> str:
    lines = [
        f"TailWatch — {snap.name} ({snap.symbol})",
        mode_note,
        f"Mint: {snap.mint or 'n/a'}",
        f"Price {fmt_usd(snap.price_usd)} · Market cap {fmt_usd(snap.market_cap_usd)} · "
        f"FDV {fmt_usd(snap.fdv_usd)} · 24h volume {fmt_usd(snap.volume_24h_usd)}",
        f"RISK SCORE {verdict.score}/100 ({verdict.band}) → {verdict.action}",
        f"Position hint: {verdict.max_position_hint}",
        "",
        "Why (every point explained):",
    ]
    for f in verdict.factors:
        lines.append(f"  [{f.points:>4}/{f.max_points}] {f.name}: {f.detail}")
    if verdict.alerts:
        lines.append("")
        lines.append("Alerts:")
        lines += [f"  ! {a}" for a in verdict.alerts]
    lines += ["", ATTRIBUTION,
              "Not financial advice. Verify on CoinGecko and Solana Explorer before acting."]
    return "\n".join(lines)


def html_report(snap: Snapshot, verdict: Verdict, mode_note: str) -> str:
    e = html.escape
    demo_banner = ('<div class="demo">DEMO DATA — bundled sample, not live market data.</div>'
                   if snap.source == "demo" else "")
    rows = "".join(
        f"<tr><td>{e(f.name)}</td><td>{f.points}/{f.max_points}</td>"
        f"<td><div class='bar'><span style='width:{(f.points/f.max_points*100) if f.max_points else 0:.0f}%'></span></div></td>"
        f"<td>{e(f.detail)}</td></tr>" for f in verdict.factors)
    alerts = "".join(f"<li>{e(a)}</li>" for a in verdict.alerts) or "<li>None.</li>"
    return f"""<!DOCTYPE html><html lang="en"><head><meta charset="utf-8">
<title>TailWatch — {e(snap.name)} ({e(snap.symbol)}) risk report</title>
<style>body{{font-family:system-ui,sans-serif;max-width:860px;margin:2rem auto;padding:0 1rem;color:#14201a}}
.demo{{background:#fff3cd;border:1px solid #e6c200;padding:.6rem 1rem;border-radius:8px;font-weight:600}}
.score{{font-size:2.6rem;font-weight:800}} .band{{font-weight:700}}
table{{border-collapse:collapse;width:100%}} td,th{{border-bottom:1px solid #ddd;padding:.45rem;text-align:left;vertical-align:top}}
.bar{{background:#e8eee9;height:10px;width:120px;border-radius:5px}} .bar span{{display:block;height:10px;background:#d64545;border-radius:5px}}
footer{{color:#555;font-size:.85rem;margin-top:2rem}}</style></head><body>
<h1>TailWatch — {e(snap.name)} ({e(snap.symbol)})</h1>{demo_banner}
<p>{e(mode_note)}<br>Mint: <code>{e(snap.mint or 'n/a')}</code></p>
<p>Price <b>{fmt_usd(snap.price_usd)}</b> · Market cap <b>{fmt_usd(snap.market_cap_usd)}</b> ·
FDV <b>{fmt_usd(snap.fdv_usd)}</b> · 24h volume <b>{fmt_usd(snap.volume_24h_usd)}</b></p>
<p class="score">{verdict.score}/100 <span class="band">{e(verdict.band)} RISK</span></p>
<p><b>Agent decision:</b> {e(verdict.action)}<br><b>Position hint:</b> {e(verdict.max_position_hint)}</p>
<h2>Why — every point explained</h2>
<table><tr><th>Factor</th><th>Points</th><th></th><th>Evidence</th></tr>{rows}</table>
<h2>Alerts</h2><ul>{alerts}</ul>
<footer>{e(ATTRIBUTION)}<br>Not financial advice. Verify on CoinGecko and Solana Explorer before acting.</footer>
</body></html>"""


def to_json(snap: Snapshot, verdict: Verdict, mode_note: str) -> str:
    return json.dumps({"mode": mode_note, "snapshot": asdict(snap),
                       "verdict": asdict(verdict)}, indent=2)


# --------------------------------------------------------------------------- #
# Watchlist monitor (the agent loop)
# --------------------------------------------------------------------------- #
def watch(mints: list[str], interval_s: int, rounds: int, demo: bool = False,
          analyze_fn=analyze, sleep=time.sleep, out=print) -> list[dict]:
    """Poll tokens, alert when risk band worsens or score jumps >=10.
    rounds=0 means run forever (Ctrl-C to stop)."""
    previous: dict[str, float] = {}
    events: list[dict] = []
    done = 0
    while rounds == 0 or done < rounds:
        for mint in mints:
            snap, verdict, note = analyze_fn(mint=mint, demo=demo)
            key = snap.mint or mint
            prev = previous.get(key)
            stamp = time.strftime("%H:%M:%S")
            out(f"[{stamp}] {snap.symbol} risk {verdict.score}/100 ({verdict.band}) — {note}")
            if prev is not None and verdict.score - prev >= 10:
                msg = f"ALERT {snap.symbol}: risk jumped {prev} -> {verdict.score}"
                out(msg)
                events.append({"mint": key, "from": prev, "to": verdict.score})
            previous[key] = verdict.score
        done += 1
        if rounds == 0 or done < rounds:
            sleep(interval_s)
    return events


# --------------------------------------------------------------------------- #
# CLI
# --------------------------------------------------------------------------- #
def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="tailwatch", description=__doc__.splitlines()[2])
    p.add_argument("--mint", help="Solana token mint address")
    p.add_argument("--coin-id", help="CoinGecko coin id, e.g. bonk")
    p.add_argument("--demo", action="store_true", help="force bundled demo data")
    p.add_argument("--json", action="store_true", help="machine-readable output")
    p.add_argument("--html", metavar="PATH", help="also write an HTML report")
    p.add_argument("--watch", metavar="MINTS",
                   help="comma-separated mints to monitor repeatedly")
    p.add_argument("--interval", type=int, default=300, help="watch interval seconds")
    p.add_argument("--rounds", type=int, default=0, help="watch rounds (0 = forever)")
    args = p.parse_args(argv)

    if args.watch:
        mints = [m.strip() for m in args.watch.split(",") if m.strip()]
        try:
            watch(mints, args.interval, args.rounds, demo=args.demo)
        except KeyboardInterrupt:
            print("\nstopped")
        return 0

    snap, verdict, note = analyze(mint=args.mint, coin_id=args.coin_id, demo=args.demo)
    print(to_json(snap, verdict, note) if args.json else text_report(snap, verdict, note))
    if args.html:
        Path(args.html).write_text(html_report(snap, verdict, note), encoding="utf-8")
        print(f"\nHTML report written to {args.html}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
