#!/usr/bin/env python3
"""RealYield Radar MVP: Pobiera dane z DefiLlama, odfiltrowuje puste APY,
buduje statyczną stronę pSEO, kanał RSS, eksport CSV oraz wysyła alert na Telegram.
Używa wyłącznie standardowej biblioteki Pythona 3 (koszt utrzymania: 0 zł).
"""

from __future__ import annotations

import argparse
import csv
import datetime as dt
import gzip
import html
import json
import os
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

DEFILLAMA_YIELDS_URL = "https://yields.llama.fi/pools"
USER_AGENT = "RealYieldRadar/1.0 (+https://github.com/real-yield-radar)"

SAMPLE_POOLS: list[dict[str, Any]] = [
    {
        "pool": "sample-sky-susds",
        "chain": "Ethereum",
        "project": "sky-lending",
        "symbol": "SUSDS",
        "tvlUsd": 1850000000,
        "apyBase": 3.82,
        "apyReward": 0.0,
        "apy": 3.82,
        "ilRisk": "no",
        "stablecoin": True,
        "exposure": "single",
    },
    {
        "pool": "sample-aave-usdc",
        "chain": "Ethereum",
        "project": "aave-v3",
        "symbol": "USDC",
        "tvlUsd": 940000000,
        "apyBase": 4.95,
        "apyReward": 0.35,
        "apy": 5.30,
        "ilRisk": "no",
        "stablecoin": True,
        "exposure": "single",
    },
    {
        "pool": "sample-lido-steth",
        "chain": "Ethereum",
        "project": "lido",
        "symbol": "STETH",
        "tvlUsd": 19500000000,
        "apyBase": 2.25,
        "apyReward": 0.0,
        "apy": 2.25,
        "ilRisk": "no",
        "stablecoin": False,
        "exposure": "single",
    },
    {
        "pool": "sample-junk-inflation-farm",
        "chain": "Arbitrum",
        "project": "fake-yield-protocol",
        "symbol": "JUNK-ETH",
        "tvlUsd": 25000000,
        "apyBase": 0.4,
        "apyReward": 145.0,
        "apy": 145.4,
        "ilRisk": "yes",
        "stablecoin": False,
        "exposure": "multi",
    },
]


def load_config(config_path: Path) -> dict[str, Any]:
    with config_path.open("r", encoding="utf-8") as f:
        return json.load(f)


def fetch_yield_pools(timeout: int = 25) -> list[dict[str, Any]]:
    req = urllib.request.Request(
        DEFILLAMA_YIELDS_URL,
        headers={
            "User-Agent": USER_AGENT,
            "Accept": "application/json",
            "Accept-Encoding": "gzip",
        },
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        raw = resp.read()
        if resp.headers.get("Content-Encoding", "").lower() == "gzip":
            raw = gzip.decompress(raw)
        payload = json.loads(raw.decode("utf-8"))
    data = payload.get("data")
    if not isinstance(data, list):
        raise ValueError("Nieoczekiwany format odpowiedzi z DefiLlama API")
    return data


def compute_real_yield_score(pool: dict[str, Any]) -> dict[str, Any] | None:
    """Waliduje pulę i wylicza udział zysku bazowego (Real Yield) vs pustych nagród."""
    apy = float(pool.get("apy") or 0.0)
    apy_base = float(pool.get("apyBase") or 0.0)
    apy_reward = float(pool.get("apyReward") or 0.0)
    tvl = float(pool.get("tvlUsd") or 0.0)
    il_risk = str(pool.get("ilRisk") or "unknown").lower()

    if apy <= 0 or tvl <= 0:
        return None

    base_share = min(1.0, max(0.0, apy_base / apy)) if apy > 0 else 0.0

    # Prosty, przejrzysty scoring (0-100): premia za wysoki udział apyBase i duże TVL
    tvl_score = min(30.0, (tvl / 500_000_000) * 30.0)
    base_score = base_share * 55.0
    il_bonus = 15.0 if il_risk == "no" else 0.0
    quality_score = round(tvl_score + base_score + il_bonus, 1)

    return {
        "pool_id": str(pool.get("pool") or ""),
        "project": str(pool.get("project") or "unknown"),
        "chain": str(pool.get("chain") or "unknown"),
        "symbol": str(pool.get("symbol") or "unknown"),
        "tvl_usd": round(tvl, 2),
        "apy_total": round(apy, 2),
        "apy_base": round(apy_base, 2),
        "apy_reward": round(apy_reward, 2),
        "base_share_pct": round(base_share * 100.0, 1),
        "il_risk": il_risk,
        "stablecoin": bool(pool.get("stablecoin")),
        "exposure": str(pool.get("exposure") or "unknown"),
        "quality_score": quality_score,
    }


def filter_opportunities(
    raw_pools: list[dict[str, Any]], filters: dict[str, Any]
) -> list[dict[str, Any]]:
    min_tvl = float(filters.get("min_tvl_usd", 10_000_000))
    min_apy = float(filters.get("min_apy_pct", 1.5))
    max_apy = float(filters.get("max_apy_pct", 35.0))
    min_base_share = float(filters.get("min_base_share_ratio", 0.65))
    allowed_il = {str(x).lower() for x in filters.get("allowed_il_risk", ["no"])}
    top_n = int(filters.get("top_n", 25))

    results: list[dict[str, Any]] = []
    for raw in raw_pools:
        item = compute_real_yield_score(raw)
        if item is None:
            continue
        if item["tvl_usd"] < min_tvl:
            continue
        if not (min_apy <= item["apy_total"] <= max_apy):
            continue
        if (item["base_share_pct"] / 100.0) < min_base_share:
            continue
        if allowed_il and item["il_risk"] not in allowed_il:
            continue
        results.append(item)

    results.sort(key=lambda x: (x["quality_score"], x["tvl_usd"]), reverse=True)
    return results[:top_n]


def format_usd(value: float) -> str:
    if value >= 1_000_000_000:
        return f"${value / 1_000_000_000:.2f}B"
    if value >= 1_000_000:
        return f"${value / 1_000_000:.1f}M"
    return f"${value:,.0f}"


def generate_ai_summary(
    opportunities: list[dict[str, Any]], api_key: str | None
) -> str:
    """Opcjonalne podsumowanie przez darmowe Gemini API; fallback deterministyczny bez klucza."""
    if not opportunities:
        return "Brak pul spełniających restrykcyjne kryteria Real Yield w tym uruchomieniu."

    top3 = opportunities[:3]
    fallback = (
        "Dzisiejszy ranking otwierają: "
        + ", ".join(
            f"{p['project'].upper()} ({p['symbol']} na {p['chain']}: "
            f"{p['apy_total']}% APY, z czego {p['base_share_pct']}% to realny zysk bazowy)"
            for p in top3
        )
        + ". Wszystkie pozycje przeszły filtr odcinający puste emisje tokenów."
    )

    if not api_key:
        return fallback

    prompt = (
        "Napisz zwięzłe, 2-3 zdaniowe podsumowanie analityczne po polsku (bez porad inwestycyjnych) "
        "dla dzisiejszych 3 najwyżej ocenionych pul Real Yield:\n"
        + json.dumps(top3, ensure_ascii=False)
    )
    endpoint = (
        "https://generativelanguage.googleapis.com/v1beta/models/"
        f"gemini-2.5-flash:generateContent?key={api_key}"
    )
    body = json.dumps({"contents": [{"parts": [{"text": prompt}]}]}).encode("utf-8")
    req = urllib.request.Request(
        endpoint,
        data=body,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        text = (
            data.get("candidates", [{}])[0]
            .get("content", {})
            .get("parts", [{}])[0]
            .get("text", "")
            .strip()
        )
        return text or fallback
    except (urllib.error.URLError, TimeoutError, ValueError, KeyError):
        return fallback


def write_csv(opportunities: list[dict[str, Any]], out_path: Path) -> None:
    out_path.parent.mkdir(parents=True, exist_ok=True)
    fieldnames = [
        "project",
        "chain",
        "symbol",
        "tvl_usd",
        "apy_total",
        "apy_base",
        "apy_reward",
        "base_share_pct",
        "il_risk",
        "stablecoin",
        "quality_score",
    ]
    with out_path.open("w", encoding="utf-8", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames)
        writer.writeheader()
        for row in opportunities:
            writer.writerow({k: row[k] for k in fieldnames})


def write_rss(
    opportunities: list[dict[str, Any]], config: dict[str, Any], out_path: Path, now_utc: dt.datetime
) -> None:
    out_path.parent.mkdir(parents=True, exist_ok=True)
    site_url = html.escape(config.get("site_url", "https://example.com"))
    title = html.escape(config.get("site_title", "RealYield Radar"))
    pub_date = now_utc.strftime("%a, %d %b %Y %H:%M:%S +0000")

    items_xml = []
    for idx, p in enumerate(opportunities[:10], start=1):
        item_title = html.escape(
            f"#{idx} {p['project']} ({p['symbol']} / {p['chain']}) — {p['apy_total']}% APY [Real Yield {p['base_share_pct']}%]"
        )
        desc = html.escape(
            f"TVL: {format_usd(p['tvl_usd'])} | APY bazowe: {p['apy_base']}% | "
            f"Nagrody tokenowe: {p['apy_reward']}% | Ryzyko IL: {p['il_risk']} | Ocena: {p['quality_score']}/100"
        )
        guid = html.escape(f"{p['pool_id']}-{now_utc.strftime('%Y%m%d')}")
        items_xml.append(
            f"""    <item>
      <title>{item_title}</title>
      <link>{site_url}</link>
      <guid isPermaLink="false">{guid}</guid>
      <pubDate>{pub_date}</pubDate>
      <description>{desc}</description>
    </item>"""
        )

    rss_xml = f"""<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0">
  <channel>
    <title>{title}</title>
    <link>{site_url}</link>
    <description>Automatyczny monitoring wiarygodnych okazji Real Yield w DeFi.</description>
    <lastBuildDate>{pub_date}</lastBuildDate>
{chr(10).join(items_xml)}
  </channel>
</rss>
"""
    out_path.write_text(rss_xml, encoding="utf-8")


def write_html(
    opportunities: list[dict[str, Any]],
    summary: str,
    config: dict[str, Any],
    out_path: Path,
    now_utc: dt.datetime,
) -> None:
    out_path.parent.mkdir(parents=True, exist_ok=True)
    monetization = config.get("monetization", {})
    site_title = html.escape(config.get("site_title", "RealYield Radar"))
    site_subtitle = html.escape(config.get("site_subtitle", ""))
    tg_url = html.escape(monetization.get("telegram_channel_url", "#"))
    gumroad_url = html.escape(monetization.get("gumroad_product_url", "#"))
    gumroad_cta = html.escape(monetization.get("gumroad_cta_label", "Pobierz raport CSV"))
    updated_str = now_utc.strftime("%Y-%m-%d %H:%M UTC")

    rows_html = []
    for p in opportunities:
        badge = "Stablecoin" if p["stablecoin"] else "Krypto"
        badge_cls = "badge-stable" if p["stablecoin"] else "badge-asset"
        rows_html.append(
            f"""        <tr data-stable="{str(p['stablecoin']).lower()}" data-search="{html.escape((p['project'] + ' ' + p['chain'] + ' ' + p['symbol']).lower())}">
          <td><strong>{html.escape(p['project'])}</strong><br><span class="muted">{html.escape(p['chain'])}</span></td>
          <td><code>{html.escape(p['symbol'])}</code> <span class="badge {badge_cls}">{badge}</span></td>
          <td>{format_usd(p['tvl_usd'])}</td>
          <td><strong>{p['apy_total']:.2f}%</strong></td>
          <td>{p['apy_base']:.2f}% <span class="muted">({p['base_share_pct']:.0f}% real)</span></td>
          <td>{p['apy_reward']:.2f}%</td>
          <td><span class="score">{p['quality_score']:.1f}</span></td>
        </tr>"""
        )

    affiliate_cards = []
    for tool in monetization.get("affiliate_tools", []):
        affiliate_cards.append(
            f"""      <div class="card">
        <h3>{html.escape(tool.get('name', ''))}</h3>
        <p>{html.escape(tool.get('description', ''))}</p>
        <a class="btn btn-secondary" href="{html.escape(tool.get('url', '#'))}" target="_blank" rel="noopener noreferrer">{html.escape(tool.get('cta', 'Sprawdź'))}</a>
      </div>"""
        )

    page = f"""<!DOCTYPE html>
<html lang="pl">
<head>
  <meta charset="UTF-8">
  <meta name="viewport" content="width=device-width, initial-scale=1.0">
  <title>{site_title}</title>
  <meta name="description" content="{site_subtitle}">
  <style>
    :root {{
      --bg: #0b1020; --card: #131a2e; --border: #253052;
      --text: #e6ebf5; --muted: #93a1c2; --accent: #38bdf8; --green: #34d399;
    }}
    * {{ box-sizing: border-box; }}
    body {{ margin: 0; font-family: system-ui, -apple-system, sans-serif; background: var(--bg); color: var(--text); line-height: 1.55; }}
    .wrap {{ max-width: 1120px; margin: 0 auto; padding: 28px 18px 60px; }}
    header {{ display: flex; flex-wrap: wrap; justify-content: space-between; align-items: center; gap: 16px; margin-bottom: 24px; }}
    h1 {{ margin: 0 0 6px; font-size: 1.8rem; }}
    .muted {{ color: var(--muted); font-size: 0.9rem; }}
    .actions {{ display: flex; flex-wrap: wrap; gap: 10px; }}
    .btn {{ display: inline-block; padding: 10px 16px; border-radius: 8px; text-decoration: none; font-weight: 600; font-size: 0.92rem; }}
    .btn-primary {{ background: var(--accent); color: #061224; }}
    .btn-secondary {{ background: #1e2947; color: var(--text); border: 1px solid var(--border); }}
    .summary {{ background: var(--card); border: 1px solid var(--border); border-radius: 12px; padding: 16px 20px; margin-bottom: 20px; }}
    .controls {{ display: flex; flex-wrap: wrap; gap: 12px; margin-bottom: 14px; align-items: center; }}
    input, select {{ background: var(--card); color: var(--text); border: 1px solid var(--border); border-radius: 8px; padding: 9px 12px; font-size: 0.92rem; }}
    .table-box {{ overflow-x: auto; background: var(--card); border: 1px solid var(--border); border-radius: 12px; }}
    table {{ width: 100%; border-collapse: collapse; min-width: 720px; }}
    th, td {{ text-align: left; padding: 12px 14px; border-bottom: 1px solid var(--border); }}
    th {{ color: var(--muted); font-size: 0.82rem; text-transform: uppercase; letter-spacing: .04em; }}
    .badge {{ font-size: 0.72rem; padding: 2px 7px; border-radius: 999px; margin-left: 6px; }}
    .badge-stable {{ background: rgba(52, 211, 153, 0.16); color: var(--green); }}
    .badge-asset {{ background: rgba(56, 189, 248, 0.16); color: var(--accent); }}
    .score {{ font-weight: 700; color: var(--green); }}
    .grid {{ display: grid; grid-template-columns: repeat(auto-fit, minmax(240px, 1fr)); gap: 16px; margin-top: 28px; }}
    .card {{ background: var(--card); border: 1px solid var(--border); border-radius: 12px; padding: 18px; }}
    .card h3 {{ margin-top: 0; font-size: 1.05rem; }}
    footer {{ margin-top: 32px; font-size: 0.85rem; color: var(--muted); border-top: 1px solid var(--border); padding-top: 16px; }}
  </style>
</head>
<body>
  <div class="wrap">
    <header>
      <div>
        <h1>{site_title}</h1>
        <div class="muted">{site_subtitle} &middot; Aktualizacja: {updated_str}</div>
      </div>
      <div class="actions">
        <a class="btn btn-primary" href="{tg_url}" target="_blank" rel="noopener noreferrer">Darmowe alerty Telegram</a>
        <a class="btn btn-secondary" href="{gumroad_url}" target="_blank" rel="noopener noreferrer">{gumroad_cta}</a>
        <a class="btn btn-secondary" href="feed.xml">RSS</a>
      </div>
    </header>

    <section class="summary">
      <strong>Codzienny brief rynkowy:</strong> {html.escape(summary)}
    </section>

    <div class="controls">
      <input id="searchInput" type="search" placeholder="Szukaj protokołu, sieci lub tokena..." aria-label="Szukaj">
      <select id="typeFilter" aria-label="Filtruj typ">
        <option value="all">Wszystkie aktywa</option>
        <option value="true">Tylko Stablecoiny</option>
        <option value="false">Krypto / LST</option>
      </select>
    </div>

    <div class="table-box">
      <table>
        <thead>
          <tr>
            <th>Protokół / Sieć</th>
            <th>Aktywo</th>
            <th>TVL</th>
            <th>APY Razem</th>
            <th>Real Yield (Base)</th>
            <th>Emisje (Reward)</th>
            <th>Ocena</th>
          </tr>
        </thead>
        <tbody id="poolRows">
{chr(10).join(rows_html)}
        </tbody>
      </table>
    </div>

    <section class="grid">
{chr(10).join(affiliate_cards)}
    </section>

    <footer>
      Dane źródłowe: DefiLlama Public API. Strona ma charakter wyłącznie edukacyjny i informacyjny – nie stanowi porady inwestycyjnej.
      Przed podjęciem decyzji zweryfikuj audyty smart kontraktów i ryzyko protokołu (DYOR).
    </footer>
  </div>

  <script>
    const searchInput = document.getElementById('searchInput');
    const typeFilter = document.getElementById('typeFilter');
    const rows = Array.from(document.querySelectorAll('#poolRows tr'));
    function applyFilter() {{
      const q = searchInput.value.trim().toLowerCase();
      const t = typeFilter.value;
      for (const row of rows) {{
        const matchesQuery = !q || row.dataset.search.includes(q);
        const matchesType = t === 'all' || row.dataset.stable === t;
        row.style.display = (matchesQuery && matchesType) ? '' : 'none';
      }}
    }}
    searchInput.addEventListener('input', applyFilter);
    typeFilter.addEventListener('change', applyFilter);
  </script>
</body>
</html>
"""
    out_path.write_text(page, encoding="utf-8")


def send_telegram_digest(
    opportunities: list[dict[str, Any]],
    summary: str,
    config: dict[str, Any],
    bot_token: str,
    chat_id: str,
) -> bool:
    top5 = opportunities[:5]
    lines = ["📊 *RealYield Radar — Top 5 Zweryfikowanych Okazji*", "", summary, ""]
    for i, p in enumerate(top5, start=1):
        lines.append(
            f"{i}. *{p['project']}* (`{p['symbol']}` / {p['chain']}) — "
            f"*{p['apy_total']}% APY* (Real: {p['base_share_pct']}%, TVL: {format_usd(p['tvl_usd'])})"
        )
    site_url = config.get("site_url", "")
    gumroad_url = config.get("monetization", {}).get("gumroad_product_url", "")
    lines.append("")
    if site_url:
        lines.append(f"🌐 Pełna tabela: {site_url}")
    if gumroad_url:
        lines.append(f"📁 Baza CSV + Checklista DYOR: {gumroad_url}")

    payload = json.dumps(
        {
            "chat_id": chat_id,
            "text": "\n".join(lines),
            "parse_mode": "Markdown",
            "disable_web_page_preview": True,
        }
    ).encode("utf-8")
    req = urllib.request.Request(
        f"https://api.telegram.org/bot{bot_token}/sendMessage",
        data=payload,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=15) as resp:
        res = json.loads(resp.read().decode("utf-8"))
        return bool(res.get("ok"))


def run_pipeline(
    base_dir: Path, offline_sample: bool = False, send_telegram: bool = False
) -> dict[str, Any]:
    config = load_config(base_dir / "config.json")
    raw_pools = SAMPLE_POOLS if offline_sample else fetch_yield_pools()
    opportunities = filter_opportunities(raw_pools, config.get("filters", {}))

    now_utc = dt.datetime.now(dt.timezone.utc)
    summary = generate_ai_summary(opportunities, os.environ.get("GEMINI_API_KEY"))

    dist_dir = base_dir / "dist"
    data_dir = dist_dir / "data"
    data_dir.mkdir(parents=True, exist_ok=True)

    (data_dir / "opportunities.json").write_text(
        json.dumps(
            {
                "updated_utc": now_utc.isoformat(),
                "summary": summary,
                "count": len(opportunities),
                "opportunities": opportunities,
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )
    write_csv(opportunities, data_dir / "weekly_report.csv")
    write_rss(opportunities, config, dist_dir / "feed.xml", now_utc)
    write_html(opportunities, summary, config, dist_dir / "index.html", now_utc)

    telegram_sent = False
    if send_telegram:
        bot_token = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
        chat_id = os.environ.get("TELEGRAM_CHAT_ID", "").strip()
        if bot_token and chat_id:
            telegram_sent = send_telegram_digest(
                opportunities, summary, config, bot_token, chat_id
            )

    return {
        "count": len(opportunities),
        "dist_dir": str(dist_dir),
        "telegram_sent": telegram_sent,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="RealYield Radar MVP generator")
    parser.add_argument(
        "--offline-sample",
        action="store_true",
        help="Użyj lokalnych danych przykładowych zamiast zapytań sieciowych",
    )
    parser.add_argument(
        "--send-telegram",
        action="store_true",
        help="Wyślij podsumowanie na kanał Telegram (wymaga TELEGRAM_BOT_TOKEN i TELEGRAM_CHAT_ID)",
    )
    args = parser.parse_args()

    base_dir = Path(__file__).resolve().parent.parent
    result = run_pipeline(
        base_dir=base_dir,
        offline_sample=args.offline_sample,
        send_telegram=args.send_telegram,
    )
    print(json.dumps(result, ensure_ascii=False))


if __name__ == "__main__":
    main()
