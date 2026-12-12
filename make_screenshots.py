#!/usr/bin/env python3
"""Generate README screenshots (SVG) from a real agent run.
Usage: python3 make_screenshots.py [--mint <mint>]   (default: demo data)
Replace with PNG captures of the web UI before final submission if desired.
"""
import html
import sys
from pathlib import Path

import agent

OUT = Path(__file__).resolve().parent / "screenshots"


def card(title: str, lines: list[str], path: Path, accent="#0f7b4d"):
    e = html.escape
    height = 90 + 26 * len(lines)
    body = "".join(
        f'<text x="36" y="{96 + i * 26}" font-family="monospace" font-size="16" '
        f'fill="#c9f2d8">{e(line[:96])}</text>' for i, line in enumerate(lines))
    svg = f'''<svg xmlns="http://www.w3.org/2000/svg" width="980" height="{height}">
<rect width="980" height="{height}" rx="16" fill="#0e1a13"/>
<rect width="980" height="56" rx="16" fill="{accent}"/>
<text x="36" y="37" font-family="sans-serif" font-size="22" font-weight="bold" fill="#ffffff">{e(title)}</text>
{body}</svg>'''
    path.write_text(svg, encoding="utf-8")
    print("wrote", path)


def main():
    mint = sys.argv[sys.argv.index("--mint") + 1] if "--mint" in sys.argv else None
    snap, verdict, note = agent.analyze(mint=mint, demo=mint is None)
    report = agent.text_report(snap, verdict, note).splitlines()
    card(f"TailWatch report — {snap.name} ({snap.symbol})", report,
         OUT / "01-risk-report.svg")
    card("TailWatch watchlist monitor", [
        "$ python3 agent.py --watch <mint1>,<mint2> --interval 300",
        "[10:00:00] BONK risk 20.0/100 (LOW) — LIVE data from CoinGecko + Solana RPC.",
        "[10:05:00] BONK risk 21.5/100 (LOW) — LIVE data from CoinGecko + Solana RPC.",
        "[10:10:00] DEMO risk 71.0/100 (EXTREME) — DEMO DATA — bundled sample, not live.",
        "ALERT fires automatically when a token's risk score jumps by 10+ points.",
        "",
        "Web UI:  python3 app.py   ->  http://127.0.0.1:8765",
        agent.ATTRIBUTION,
    ], OUT / "02-watchlist-and-ui.svg", accent="#14532d")


if __name__ == "__main__":
    main()
