"""Generate a static read-only dashboard from journal.csv (no web server)."""

import argparse
import csv
import html
from collections import Counter
from pathlib import Path


def render(rows):
    values = []

    for r in rows:
        try:
            profit = float(r.get("profit") or 0)
        except (ValueError, TypeError):
            continue
        values.append(profit)

    wins = sum(x > 0 for x in values)
    losses = sum(x < 0 for x in values)
    sides = Counter(r.get("side", "?") for r in rows)

    body = "".join(
        "<tr>"
        + "".join(
            f"<td>{html.escape(r.get(k, ''))}</td>"
            for k in (
                "time_open",
                "time_close",
                "symbol",
                "side",
                "volume",
                "price_open",
                "price_close",
                "profit",
                "exit_reason",
            )
        )
        + "</tr>"
        for r in rows[-100:][::-1]
    )

    if not body:
        body = '<tr><td colspan="9">No closed trades recorded.</td></tr>'

    win_rate = wins / len(values) * 100 if values else 0

    return f"""<!doctype html>
<html>
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width">
<title>Deriv MT5 Bot Dashboard</title>
<style>
body{{font:15px system-ui;margin:24px;background:#101827;color:#e5e7eb}}
.grid{{display:grid;grid-template-columns:repeat(auto-fit,minmax(150px,1fr));gap:12px}}
.card{{background:#1f2937;padding:16px;border-radius:12px}}
.value{{font-size:1.5rem;font-weight:bold}}
table{{width:100%;border-collapse:collapse;display:block;overflow:auto;margin-top:20px}}
td,th{{padding:9px;border-bottom:1px solid #374151;white-space:nowrap}}
.note{{color:#fbbf24}}
</style>
</head>
<body>
<h1>Deriv MT5 Bot — Trade Journal</h1>
<p class="note">Read-only report. It does not connect to MT5 or control orders.</p>
<div class="grid">
<div class="card">Closed trades<div class="value">{len(values)}</div></div>
<div class="card">Net P/L<div class="value">{sum(values):.2f}</div></div>
<div class="card">Win rate<div class="value">{win_rate:.1f}%</div></div>
<div class="card">Wins / losses<div class="value">{wins} / {losses}</div></div>
<div class="card">BUY / SELL
<div class="value">
{sides.get("BUY", 0)} / {sides.get("SELL", 0)}
</div></div>
</div>
<table>
<thead>
<tr>
<th>Opened</th><th>Closed</th><th>Symbol</th><th>Side</th>
<th>Lots</th><th>Entry</th><th>Exit</th><th>P/L</th><th>Reason</th>
</tr>
</thead>
<tbody>{body}</tbody>
</table>
</body>
</html>"""


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--journal", default="journal.csv")
    p.add_argument("--output", default="dashboard.html")
    a = p.parse_args()
    source = Path(a.journal)
    rows = []

    if source.exists():
        with source.open(newline="", encoding="utf-8") as f:
            rows = list(csv.DictReader(f))

    Path(a.output).write_text(render(rows), encoding="utf-8")


if __name__ == "__main__":
    main()
