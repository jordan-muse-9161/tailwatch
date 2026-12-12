#!/usr/bin/env python3
"""
TailWatch web UI — zero-dependency (Python stdlib http.server).

Run:  python3 app.py            # http://127.0.0.1:8765
      PORT=8080 python3 app.py  # custom port (hosting platforms set PORT)

Routes:
  /                     dashboard: enter a Solana mint or CoinGecko id
  /api/analyze?mint=..  JSON verdict (also ?coin_id=bonk, ?demo=1)
  /report?mint=..       full HTML report
"""
from __future__ import annotations

import json
import os
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

import agent

DASHBOARD = """<!DOCTYPE html><html lang="en"><head><meta charset="utf-8">
<title>TailWatch — Solana long-tail token risk agent</title>
<style>body{font-family:system-ui,sans-serif;max-width:820px;margin:2.5rem auto;padding:0 1rem;color:#14201a}
input{width:100%;padding:.7rem;font-size:1rem;border:1px solid #bbb;border-radius:8px}
button{padding:.7rem 1.4rem;font-size:1rem;border:0;border-radius:8px;background:#0f7b4d;color:#fff;cursor:pointer}
.row{display:flex;gap:.6rem}.row input{flex:1} pre{background:#0e1a13;color:#c9f2d8;padding:1rem;border-radius:10px;overflow:auto}
footer{color:#555;font-size:.85rem;margin-top:2rem}</style></head><body>
<h1>🦎 TailWatch</h1>
<p>Before you ape into a small-cap Solana token, TailWatch fuses <b>CoinGecko</b>
market data with <b>Solana on-chain</b> facts into one transparent 0–100 risk
score, a plain-English verdict, and alerts.</p>
<div class="row"><input id="q" placeholder="Solana mint address — or CoinGecko id like bonk">
<button onclick="run()">Analyze</button></div>
<p><button onclick="demo()">Run demo (sample data, labelled)</button>
<a href="/report?demo=1">Sample HTML report</a></p>
<pre id="out">Result will appear here…</pre>
<footer>Market data by CoinGecko (https://www.coingecko.com) · On-chain data via Solana JSON-RPC<br>
Not financial advice.</footer>
<script>
async function show(url){const o=document.getElementById('out');o.textContent='Analyzing…';
 try{const r=await fetch(url);const j=await r.json();
 o.textContent=j.mode+'\\n'+j.snapshot.name+' ('+j.snapshot.symbol+')\\nRISK '+
 j.verdict.score+'/100 ('+j.verdict.band+') → '+j.verdict.action+'\\n\\n'+
 j.verdict.factors.map(f=>'['+f.points+'/'+f.max_points+'] '+f.name+': '+f.detail).join('\\n')+
 (j.verdict.alerts.length?'\\n\\nAlerts:\\n'+j.verdict.alerts.map(a=>'! '+a).join('\\n'):'');
 }catch(e){o.textContent='Error: '+e}}
function run(){const q=document.getElementById('q').value.trim();
 const isMint=q.length>=32&&!q.includes(' ');
 show('/api/analyze?'+(isMint?'mint=':'coin_id=')+encodeURIComponent(q))}
function demo(){show('/api/analyze?demo=1')}
</script></body></html>"""


class Handler(BaseHTTPRequestHandler):
    def _send(self, body: str, content_type: str, status: int = 200):
        data = body.encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):  # noqa: N802 (stdlib naming)
        parsed = urlparse(self.path)
        qs = {k: v[0] for k, v in parse_qs(parsed.query).items()}
        demo = qs.get("demo") in ("1", "true", "yes")
        if parsed.path == "/":
            self._send(DASHBOARD, "text/html; charset=utf-8")
        elif parsed.path == "/api/analyze":
            snap, verdict, note = agent.analyze(
                mint=qs.get("mint"), coin_id=qs.get("coin_id"), demo=demo)
            self._send(agent.to_json(snap, verdict, note), "application/json")
        elif parsed.path == "/report":
            snap, verdict, note = agent.analyze(
                mint=qs.get("mint"), coin_id=qs.get("coin_id"), demo=demo)
            self._send(agent.html_report(snap, verdict, note),
                       "text/html; charset=utf-8")
        elif parsed.path == "/healthz":
            self._send(json.dumps({"ok": True}), "application/json")
        else:
            self._send("not found", "text/plain", 404)

    def log_message(self, *args):  # keep console clean; never log query secrets
        pass


def main():
    port = int(os.environ.get("PORT", "8765"))
    server = ThreadingHTTPServer(("0.0.0.0", port), Handler)
    print(f"TailWatch UI on http://127.0.0.1:{port}  (Ctrl-C to stop)")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
