"""Private-chat webhook for the free RealYield Radar Telegram bot."""

import hmac
import json
import os
import re
import math
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from urllib.parse import quote
from zoneinfo import ZoneInfo
import urllib.request
from functools import lru_cache
from html import escape
from http.server import BaseHTTPRequestHandler
from pathlib import Path
from urllib.error import HTTPError

from src import bot_stats
from src.radar import fetch_yield_pools, filter_opportunities, format_usd, load_config

CONFIG_PATH = Path(__file__).resolve().parents[1] / "config.json"
HELP = (
    "RealYield Radar · free market bot\n"
    "/morning — macro dashboard and risk calendar\n"
    "/analysis TICKER — trend, levels and scenarios\n"
    "/decision — scan stocks, crypto and Forex for potential breakouts\n"
    "/decision stocks, /decision crypto, /decision forex or /decision TICKER — scan one market or analyse a symbol\n"
    "/setup stocks or /setup crypto — breakout watchlists\n"
    "/hot stocks or /hot crypto — entry, exit and exposure checklist\n"
    "/sentiment — Fear & Greed, funding and BTC dominance\n"
    "/market — US and global ETFs, plus the VIX\n"
    "/stocks — US stock watchlist and trend filter\n"
    "/news — market headlines\n"
    "/crypto — BTC, ETH and SOL\n"
    "/newcoins — new crypto catalogue entries\n"
    "/radar — up to five DeFi pools\n"
    "/method — DeFi filters and risks\n"
    "/help — command list\n/privacy — usage statistics"
)


MARKET_GROUPS = {
    "/rynek": {"SPY": "S&P 500", "QQQ": "Nasdaq-100", "VT": "Global stocks", "^VIX": "VIX volatility"},
    "/akcje": {"MSFT": "Microsoft", "NVDA": "Nvidia", "GOOGL": "Alphabet", "JPM": "JPMorgan", "XOM": "ExxonMobil"},
}
NEW_YORK = ZoneInfo("America/New_York")


def daily_prices(symbol):
    url = f"https://query2.finance.yahoo.com/v8/finance/chart/{quote(symbol, safe='')}?range=3mo&interval=1d"
    request = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    try:
        with urllib.request.urlopen(request, timeout=6) as result:
            chart = json.load(result)["chart"]["result"][0]
        closes = chart["indicators"]["quote"][0]["close"]
        now = datetime.now(NEW_YORK)
        days = {}
        for stamp, close in zip(chart["timestamp"], closes):
            day = datetime.fromtimestamp(stamp, NEW_YORK).date()
            if isinstance(close, (int, float)) and math.isfinite(close) and close > 0:
                if day < now.date() or (day == now.date() and now.hour >= 17):
                    days[day] = close
        recent = sorted(days.items())[-50:]
        if len(recent) < 50 or (now.date() - recent[-1][0]).days > 5:
            return None
        return recent
    except (OSError, ValueError, KeyError, TypeError, IndexError, OverflowError):
        return None


def market_report(command):
    group = MARKET_GROUPS[command]
    title = "Market · latest completed sessions" if command == "/rynek" else "Stocks · US watchlist"
    lines = [title, ""]
    with ThreadPoolExecutor(max_workers=len(group)) as executor:
        reports = list(executor.map(daily_prices, group))
    for (symbol, name), prices in zip(group.items(), reports):
        if prices is None:
            lines.append(f"{symbol} · {name}: no recent data")
            continue
        date, last = prices[-1]
        change = (last / prices[-2][1] - 1) * 100
        sma50 = sum(price for _, price in prices) / 50
        distance = (last / sma50 - 1) * 100
        lines.append(f"{symbol} · {name}: {last:.2f} ({change:+.2f}% session, {date:%d.%m.%Y})")
        if symbol != "^VIX":
            signal = "wait for the trend to improve" if distance < 0 else (
                "wait for a calmer entry" if distance > 8 else "watch and check valuation and risk"
            )
            lines.append(f"  {distance:+.1f}% from the 50-session average · {signal}")
    if not any(reports):
        return "\n".join(lines + ["", "Not enough data to assess the market. Try again later."])
    lines += [
        "",
        "Trend filter: below the 50-session average, wait. More than 8% above it, avoid chasing the rally. "
        "Check earnings, valuation and upcoming events before acting on the technical signal.",
        "Source: https://finance.yahoo.com/markets/ · Prices in USD, VIX in index points.",
    ]
    return "\n".join(lines)


def market_news(hours=72, limit=4):
    source = "https://feeds.content.dowjones.io/public/rss/mw_topstories"
    try:
        request = urllib.request.Request(source, headers={"User-Agent": "Mozilla/5.0"})
        with urllib.request.urlopen(request, timeout=7) as result:
            root = ET.fromstring(result.read(524288))
        now = datetime.now(timezone.utc)
        headlines = []
        for item in root.findall("./channel/item"):
            title = " ".join((item.findtext("title") or "").split())
            link = (item.findtext("link") or "").strip()
            published = parsedate_to_datetime(item.findtext("pubDate") or "")
            if title and link.startswith("https://www.marketwatch.com/") and now - timedelta(hours=hours) <= published <= now:
                headlines.append(f"• {published.astimezone(WARSAW):%d.%m.%Y %H:%M %Z} · {title[:250]}\n{link[:450]}")
            if len(headlines) == limit:
                break
        if headlines:
            return "Market headlines · MarketWatch\n\n" + "\n\n".join(headlines)
    except (OSError, ET.ParseError, ValueError, TypeError, OverflowError):
        pass
    return "No fresh MarketWatch headlines. https://www.marketwatch.com/"


def crypto_report(new_coins=False):
    if new_coins:
        source = "https://api.coinpaprika.com/v1/coins"
        fallback = "New listings are unavailable. https://coinpaprika.com/"
    else:
        source = (
            "https://api.coingecko.com/api/v3/coins/markets"
            "?vs_currency=usd&ids=bitcoin,ethereum,solana&price_change_percentage=24h,7d"
        )
        fallback = "CoinGecko data is temporarily unavailable. https://www.coingecko.com/"
    try:
        request = urllib.request.Request(source, headers={"Accept": "application/json"})
        with urllib.request.urlopen(request, timeout=7) as result:
            data = json.load(result)
        if not isinstance(data, list):
            return fallback
        if new_coins:
            candidates = [coin for coin in data if coin.get("is_active") and coin.get("is_new")]
            candidates.sort(key=lambda coin: coin.get("rank") or 10**9)
            lines = ["Crypto · new CoinPaprika catalogue entries", "Source update time unknown.", ""]
            for coin in candidates[:6]:
                lines.append(
                    f"• {coin['symbol'][:22]} · {coin['name'][:80]}\n"
                    f"https://coinpaprika.com/coin/{quote(coin['id'], safe='-')}/"
                )
            if not candidates:
                lines.append("The source currently flags no active entries as new.")
            lines += [
                "",
                "A new catalogue entry may have an earlier launch date.",
                "Wait if you cannot verify the contract, liquidity or token unlock schedule.",
            ]
            return "\n".join(lines)
        lines = ["Crypto · BTC, ETH and SOL · USD", ""]
        now = datetime.now(timezone.utc)
        for coin in data:
            updated = datetime.fromisoformat(coin["last_updated"].replace("Z", "+00:00"))
            change = coin.get("price_change_percentage_24h_in_currency")
            week = coin.get("price_change_percentage_7d_in_currency")
            price = coin.get("current_price")
            if not all(isinstance(v, (int, float)) and math.isfinite(v) for v in (price, change, week)):
                continue
            if not timedelta(0) <= now - updated <= timedelta(hours=2):
                continue
            signal = "wait for volatility to ease" if abs(change) >= 5 else "watch the trend and liquidity"
            lines.append(
                f"• {coin['symbol'].upper()} · ${price:,.2f} · 24 h {change:+.1f}% · 7 days {week:+.1f}%\n"
                f"  {updated:%d.%m.%Y %H:%M} UTC · {signal}"
            )
        if len(lines) == 2:
            return fallback
        lines += [
            "",
            "Volatility flag: a move of at least 5% over 24 hours.",
            "Source: https://www.coingecko.com/",
        ]
        return "\n".join(lines)
    except (OSError, ValueError, TypeError, KeyError, AttributeError, OverflowError):
        return fallback


DISCLAIMER = "This analysis is for educational purposes and does not constitute investment advice."
WARSAW = ZoneInfo("Europe/Warsaw")
CRYPTO = {"BTC": "BTC-USD", "ETH": "ETH-USD", "SOL": "SOL-USD", "XRP": "XRP-USD",
          "BNB": "BNB-USD", "DOGE": "DOGE-USD", "ADA": "ADA-USD", "AVAX": "AVAX-USD"}


def public_data(url, decode=json.loads):
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
        with urllib.request.urlopen(req, timeout=6) as result:
            return decode(result.read(1048576))
    except (OSError, ValueError, ET.ParseError):
        return None


def asset_analysis(raw_symbol, decision=False):
    label = raw_symbol.upper().removeprefix("$")
    symbol = market_symbol(label)
    if not re.fullmatch(r"[A-Z0-9][A-Z0-9.^=-]{0,20}", symbol):
        return "Usage: /analysis NVDA, /analysis BTC or /analysis XAUUSD=X."
    escaped = quote(symbol, safe="")
    source = f"https://finance.yahoo.com/quote/{escaped}/"
    chart = public_data(f"https://query2.finance.yahoo.com/v8/finance/chart/{escaped}?range=1y&interval=1d")
    try:
        result = chart["chart"]["result"][0]
        meta = result["meta"]
        price = float(meta["regularMarketPrice"])
        currency = meta["currency"]
        observed = datetime.fromtimestamp(meta["regularMarketTime"], timezone.utc)
        now = datetime.now(timezone.utc)
        if not math.isfinite(price) or price <= 0 or not timedelta(0) <= now - observed <= timedelta(days=5):
            raise ValueError("Stale quote")
        zone = ZoneInfo(meta.get("exchangeTimezoneName") or "UTC")
        quotes = result["indicators"]["quote"][0]
        adjusted = result["indicators"].get("adjclose", [{}])[0].get("adjclose", quotes["close"])
        bars = []
        for stamp, close, low, high, volume in zip(result["timestamp"], adjusted, quotes["low"], quotes["high"], quotes["volume"]):
            if datetime.fromtimestamp(stamp, zone).date() >= now.astimezone(zone).date():
                continue
            if all(isinstance(x, (int, float)) and math.isfinite(x) and x > 0 for x in (close, low, high)):
                bars.append((close, low, high, volume))
        if len(bars) < 201:
            return f"{symbol}: price {price:.6g} {currency} ({observed.astimezone(WARSAW):%d.%m.%Y %H:%M} PL). Insufficient price history for a full analysis.\n{source}"
        closes = [row[0] for row in bars]
        sma50 = sum(closes[-50:]) / 50
        sma200 = sum(closes[-200:]) / 200
        moves = [b-a for a,b in zip(closes, closes[1:])]
        gain = sum(max(m, 0) for m in moves[:14]) / 14
        loss = sum(max(-m, 0) for m in moves[:14]) / 14
        for move in moves[14:]:
            gain = (13 * gain + max(move, 0)) / 14
            loss = (13 * loss + max(-move, 0)) / 14
        rsi = 100 * gain / (gain + loss) if gain + loss else 50
        support = min(row[1] for row in bars[-20:])
        resistance = max(row[2] for row in bars[-20:])
        volumes = [row[3] for row in bars[-20:] if isinstance(row[3], (int, float)) and row[3] > 0]
        vol = f"{volumes[-1] / (sum(volumes[:-1]) / 19):.2f}× the previous 19-session average" if len(volumes) == 20 else "unavailable"
    except (KeyError, TypeError, IndexError, ValueError, OverflowError):
        return f"No recent data for {symbol}. Check the ticker. For other crypto assets, use a pair such as LINK-USD.\n{source}"
    number = lambda level: f"{level:.6g}"
    clock = observed.astimezone(WARSAW)
    catalysts = "check earnings dates, company guidance and the macro calendar"
    if symbol in FOREX_LABELS:
        catalysts = "check both central banks, inflation releases and employment data"
    elif symbol.endswith("-USD"):
        catalysts = "check unlock dates, liquidity and project announcements"
    if decision:
        risk = price - support
        reward = resistance - price
        ratio = reward / risk if risk > 0 and reward > 0 else None
        if price <= support:
            verdict = "WAIT — price is at or below support. Look for a sustained recovery before reassessing."
        elif price >= resistance:
            verdict = "WAIT FOR A RETEST — price is at or above resistance. Look for a close above it and a retest that holds."
        elif price < sma50:
            verdict = "WAIT — price is below its 50-session average. Look for a trend recovery."
        elif ratio is not None and ratio >= 2:
            verdict = "WATCH — the distance to resistance is at least twice the distance to support. Look for confirmation before entering."
        else:
            verdict = "WAIT — the remaining upside to resistance is less than twice the distance to support."
        ratio_note = (
            f"At the quoted price: downside to support {risk / price:.1%}, upside to resistance "
            f"{reward / price:.1%}, modelled reward/risk {ratio:.2f}×."
            if ratio is not None else "The current quote is outside the support-to-resistance range, so no comparable ratio is shown."
        )
        return (
            f"{symbol} · DECISION BRIEF\n\n"
            f"FACTS · {clock:%d.%m.%Y %H:%M} Warsaw time\n"
            f"Price {number(price)} {currency} · support {number(support)} · resistance {number(resistance)}\n"
            f"SMA50 {number(sma50)} · SMA200 {number(sma200)} · RSI {rsi:.1f}.\n\n"
            f"INTERPRETATION\n{verdict}\n{ratio_note}\n\n"
            f"Bullish base case ↑: support holds and a close above {number(resistance)} is followed by a successful retest.\n"
            f"Invalidation ↓: a close below {number(support)} invalidates this setup.\n"
            f"Before acting: {catalysts}. The model excludes fees, slippage and gaps.\n{source}"
        )
    return (
        f"{symbol} · {currency}\n\n"
        f"FACTS · {clock:%d.%m.%Y %H:%M} PL\n"
        f"Price {number(price)} · SMA50 {number(sma50)} · SMA200 {number(sma200)}\n"
        f"RSI(14) {rsi:.1f} · latest completed session volume {vol}.\n\n"
        "INTERPRETATION\n"
        f"Trend: price {'above' if price >= sma50 else 'below'} SMA50 and "
        f"{'above' if price >= sma200 else 'below'} SMA200.\n"
        f"Potential entry: {number(support)}–{number(support*1.01)}, if support holds.\n"
        f"Potential profit-taking: {number(resistance*.99)}–{number(resistance)}, near resistance.\n"
        f"Bullish base case ↑: holding support and closing above {number(resistance)} would support continuation.\n"
        f"Invalidation ↓: a close below {number(support)} invalidates the bullish case. "
        "Order execution can differ from this analytical level.\n"
        f"Catalysts and risks: {catalysts}. Levels use the last 20 completed sessions.\n{source}"
    )


def sentiment_report():
    urls = [
        "https://api.alternative.me/fng/?limit=1",
        "https://fapi.binance.com/fapi/v1/fundingRate?symbol=BTCUSDT&limit=1",
        "https://api.coingecko.com/api/v3/global",
    ]
    with ThreadPoolExecutor(max_workers=3) as executor:
        fear, funding, global_data = executor.map(public_data, urls)
    now = datetime.now(timezone.utc)
    score = rate = None
    facts = ["FACTS"]
    try:
        item = fear["data"][0]
        date = datetime.fromtimestamp(int(item["timestamp"]), timezone.utc)
        value = int(item["value"])
        if 0 <= value <= 100 and timedelta(0) <= now-date <= timedelta(days=2):
            score = value
            facts.append(f"Fear & Greed: {score}/100 ({date:%d.%m.%Y}, Alternative.me).")
    except (KeyError, TypeError, ValueError, IndexError, OverflowError):
        pass
    try:
        item = funding[-1]
        date = datetime.fromtimestamp(int(item["fundingTime"]) / 1000, timezone.utc)
        value = float(item["fundingRate"]) * 100
        if math.isfinite(value) and timedelta(0) <= now-date <= timedelta(hours=18):
            rate = value
            facts.append(f"BTCUSDT funding Binance: {rate:+.4f}% for the latest funding period ({date:%d.%m.%Y %H:%M} UTC).")
    except (KeyError, TypeError, ValueError, IndexError, OverflowError):
        pass
    try:
        row = global_data["data"]
        updated = datetime.fromtimestamp(row["updated_at"], timezone.utc)
        dominance = float(row["market_cap_percentage"]["btc"])
        if 0 <= dominance <= 100 and timedelta(0) <= now-updated <= timedelta(hours=6):
            facts.append(f"BTC dominance: {dominance:.1f}% ({updated:%d.%m.%Y %H:%M} UTC, CoinGecko).")
    except (KeyError, TypeError, ValueError, OverflowError):
        pass
    facts += [
        f"Missing fresh data: {', '.join(k for k, v in [('Fear & Greed', score), ('funding', rate)] if v is None)}."
    ] if score is None or rate is None else []
    if score is None and rate is None:
        return "\n".join(facts + ["Insufficient data to assess overheating."])
    overheated = score is not None and rate is not None and score >= 75 and rate >= .03
    interpretation = ("Both indicators point to elevated overheating risk." if overheated else
                      "The readings do not jointly meet the overheating thresholds of 75/100 and +0.03%." if score is not None and rate is not None else
                      "Only one overheating indicator is available.")
    return "\n".join(facts + [
        "", "INTERPRETATION", interpretation,
        "Bullish base case ↑: spot demand and steady funding support a rebound.",
        "Invalidation ↓: BTC loses support as volatility rises. Use /analysis BTC to see the level.",
        "Sources: https://alternative.me/crypto/fear-and-greed-index/ · https://www.binance.com/en/futures/BTCUSDT · https://www.coingecko.com/",
    ])


def bls_today():
    url = "https://www.bls.gov/schedule/news_release/bls.ics"
    calendar = public_data(url, decode=lambda raw: raw.decode("utf-8"))
    if not calendar:
        return "The BLS calendar is temporarily unavailable."
    today = datetime.now(WARSAW).date()
    releases = []
    for event in re.sub(r"\r?\n[ \t]", "", calendar).split("BEGIN:VEVENT")[1:]:
        stamp = re.search(r"^DTSTART;TZID=US-Eastern:(\d{8}T\d{6})", event, re.M)
        title = re.search(r"^SUMMARY:([^\r\n]+)", event, re.M)
        if stamp and title:
            local = datetime.strptime(stamp[1], "%Y%m%dT%H%M%S").replace(tzinfo=NEW_YORK).astimezone(WARSAW)
            if local.date() == today:
                releases.append((local, title[1][:95]))
    if not releases:
        return "No releases today in the retrieved BLS calendar."
    return "Today's BLS releases\n" + "\n".join(f"• {local:%H:%M} PL — {title}" for local, title in sorted(releases)[:3])


def morning_report():
    with ThreadPoolExecutor(max_workers=4) as executor:
        dollar, stocks, bitcoin, calendar = executor.map(
            lambda task: task(), (lambda: daily_prices("DX-Y.NYB"), lambda: daily_prices("SPY"),
                                  lambda: daily_prices("BTC-USD"), bls_today)
        )

    def move(label, rows):
        if not rows:
            return f"{label}: no recent reading"
        day, last = rows[-1]
        return f"{label}: {last:.2f} ({last/rows[-2][1]-1:+.2%}, {day:%d.%m.%Y})"

    observed = ""
    if dollar and bitcoin:
        days = sorted(set(dict(dollar)) & set(dict(bitcoin)))
        if len(days) >= 2:
            previous, latest = days[-2:]
            dxy, btc = dict(dollar), dict(bitcoin)
            observed = (
                f"From {previous:%d.%m.%Y} to {latest:%d.%m.%Y} DXY {dxy[latest]/dxy[previous]-1:+.2%}, "
                f"BTC {btc[latest]/btc[previous]-1:+.2%}. These moves occurred over the same dates. Closing times may differ.\n"
            )
    return (
        "MACRO PULSE · FACTS\n"
        f"{move('DXY', dollar)} · {move('SPY / S&P 500', stocks)}.\n"
        f"{observed}"
        "\nINTERPRETATION\n"
        "Bullish base case ↑: a weaker dollar and equities holding support would help risk sentiment.\n"
        "Invalidation ↓: a stronger dollar and a breakdown in SPY would raise downside risk for tech and crypto. "
        "Price movements alone cannot establish cause.\n"
        "\nKEY EVENTS\n"
        "Available data does not establish which events drove capital flows in the last 24 hours. "
        "Use /news for the latest headlines.\n"
        f"\nRISK RADAR\n{calendar}\n"
        "Calendars: https://www.bls.gov/schedule/ · https://www.federalreserve.gov/monetarypolicy/fomccalendars.htm\n"
        "Prices: https://finance.yahoo.com/markets/"
    )


FOREX_PAIRS = {
    "EURUSD": "EURUSD=X", "GBPUSD": "GBPUSD=X", "USDJPY": "JPY=X",
    "USDCHF": "CHF=X", "USDCAD": "CAD=X", "AUDUSD": "AUDUSD=X",
    "NZDUSD": "NZDUSD=X", "EURJPY": "EURJPY=X",
    "EURPLN": "EURPLN=X", "USDPLN": "PLN=X",
}
FOREX_LABELS = {symbol: f"{pair[:3]}/{pair[3:]}" for pair, symbol in FOREX_PAIRS.items()}
SETUP_UNIVERSES = {
    "stocks": (
        "NVDA", "MSFT", "GOOGL", "AMZN", "META", "AAPL", "AVGO", "AMD", "ORCL", "CRM",
        "ADBE", "NOW", "PLTR", "TSLA", "NFLX", "UBER", "JPM", "BAC", "GS", "MS",
        "V", "MA", "AXP", "XOM", "CVX", "COP", "SLB", "CAT", "DE", "GE",
        "HON", "RTX", "LMT", "UNP", "UPS", "WMT", "COST", "HD", "LOW", "MCD",
        "KO", "PEP", "PG", "JNJ", "LLY", "UNH", "ABBV", "MRK", "NEE", "FCX",
    ),
    "crypto": (
        "BTC-USD", "ETH-USD", "SOL-USD", "XRP-USD", "ADA-USD", "LINK-USD", "AVAX-USD",
        "BNB-USD", "DOGE-USD", "TRX-USD", "TON-USD", "SUI-USD", "DOT-USD", "LTC-USD",
        "BCH-USD", "XLM-USD", "HBAR-USD", "NEAR-USD", "UNI-USD", "AAVE-USD",
    ),
    "forex": tuple(FOREX_PAIRS.values()),
}


def market_symbol(label):
    return FOREX_PAIRS.get(label.replace("/", ""), CRYPTO.get(label, label))

@lru_cache(maxsize=256)
def scan_candidate(symbol, refresh_window):
    forex = symbol in FOREX_LABELS
    escaped = quote(symbol, safe="")
    chart = public_data(f"https://query2.finance.yahoo.com/v8/finance/chart/{escaped}?range=3mo&interval=1d")
    try:
        result = chart["chart"]["result"][0]
        meta = result["meta"]
        zone = ZoneInfo(meta.get("exchangeTimezoneName") or "UTC")
        now = datetime.now(zone)
        quotes = result["indicators"]["quote"][0]
        bars = []
        for stamp, close, high, low, volume in zip(result["timestamp"], quotes["close"], quotes["high"], quotes["low"], quotes.get("volume") or [None] * len(result["timestamp"])):
            date = datetime.fromtimestamp(stamp, zone).date()
            if date < now.date() and all(isinstance(x, (int, float)) and math.isfinite(x) and x > 0 for x in (close, high, low)):
                bars.append((date, close, high, low, volume))
        if len(bars) < 50 or (now.date() - bars[-1][0]).days > 5:
            return None
        day, close, _, _, volume = bars[-1]
        previous = bars[-21:-1]
        resistance = max(row[2] for row in previous)
        support = min(row[3] for row in bars[-6:-1])
        sma50 = sum(row[1] for row in bars[-50:]) / 50
        volumes = [row[4] for row in bars[-21:]]
        volume_ratio = None
        if not forex and all(isinstance(v, (int, float)) and math.isfinite(v) and v > 0 for v in volumes):
            volume_ratio = volume / (sum(volumes[:-1]) / 20)
        ranges = [
            max(current[2] - current[3], abs(current[2] - prior[1]), abs(current[3] - prior[1]))
            for prior, current in zip(bars[-15:-1], bars[-14:])
        ]
        atr_pct = sum(ranges) / (14 * close)
        momentum = close / previous[0][1] - 1
        distance = close / resistance - 1
        risk = (resistance-support) / resistance
        eligible = close >= sma50 and -.04 <= distance <= .03 and .005 <= risk <= .12
        if forex:
            eligible = close >= sma50 and -atr_pct <= distance <= atr_pct
        confirmed = distance > 0 and (forex or (volume_ratio or 0) >= 1.5)
        return (symbol, day, close, resistance, support, volume_ratio, distance, eligible,
                meta["currency"], atr_pct, momentum, confirmed)
    except (KeyError, TypeError, IndexError, ValueError, OverflowError):
        return None


@lru_cache(maxsize=4)
def ecb_forex_reference(refresh_window):
    feed = public_data("https://www.ecb.europa.eu/stats/eurofxref/eurofxref-daily.xml", decode=ET.fromstring)
    if feed is None:
        return None
    day = feed.find(".//{*}Cube[@time]")
    if day is None:
        return None
    rates = {row.get("currency"): row.get("rate") for row in day}
    if not rates.get("USD") or not rates.get("PLN"):
        return None
    return (f"ECB reference ({day.get('time')}): EUR/USD {rates['USD']} · "
            f"EUR/PLN {rates['PLN']}.")

def setup_report(argument, exposure=False, candidate_limit=4):
    kind = argument.strip().lower()
    kind = {'akcje': 'stocks', 'krypto': 'crypto'}.get(kind, kind)
    if kind not in SETUP_UNIVERSES or (kind == "forex" and exposure):
        return "Usage: /hot stocks or /hot crypto." if exposure else "Usage: /setup stocks or /setup crypto."
    with ThreadPoolExecutor(max_workers=18 if kind == "stocks" else 10) as executor:
        refresh_window = int(datetime.now(timezone.utc).timestamp()) // 300
        scans = list(executor.map(lambda symbol: scan_candidate(symbol, refresh_window), SETUP_UNIVERSES[kind]))
    available = [row for row in scans if row is not None]
    candidates = [row for row in available if row[7]]
    candidates.sort(key=lambda row: (row[11], row[5] or 0, -abs(row[6])), reverse=True)
    lines = [f"BREAKOUT SCAN · {kind.upper()}",
             f"FACTS: usable data for {len(available)} of {len(scans)} watchlist symbols.",
             ("Filter: close ≥ SMA50 and within one ATR(14) of the previous 20-session high."
              if kind == "forex" else
              "Filter: close ≥ SMA50, within −4% to +3% of the previous 20-session high, modelled risk 0.5–12%."), ""]
    if available:
        dates = sorted({row[1] for row in available})
        period = dates[0].strftime("%d.%m.%Y")
        if len(dates) > 1:
            period += f" – {dates[-1]:%d.%m.%Y}"
        lines.insert(2, f"Last completed candles: {period}")
    if not available:
        lines += ["Market data is currently unavailable for this watchlist. Try again later."]
    elif not candidates:
        lines += ["INTERPRETATION: wait. None of the available symbols meet all the conditions."]
    for symbol, day, close, level, support, volume, distance, _, currency, atr, momentum, confirmed in candidates[:candidate_limit]:
        target = level + 2 * (level-support)
        label = FOREX_LABELS.get(symbol, symbol)
        volume_note = f" · volume {volume:.2f}× average" if volume is not None else ""
        confirmation = "a daily close above resistance" if kind == "forex" else "a daily close above resistance on ≥1.5× volume"
        event = {"stocks": "earnings and SEC filings", "crypto": "unlocks and liquidity", "forex": "central bank and inflation releases"}[kind]
        lines += [
            f"{label} · FACTS ({day:%d.%m.%Y})",
            f"Close {close:.6g} {currency} · resistance {level:.6g} ({distance:+.2%}){volume_note}.\n"
            f"20-session change {momentum:+.2%} · ATR(14) {atr:.2%} of price.",
            "🟢 Filter confirmed · watch for a retest." if confirmed else "🟡 Watch · breakout conditions still unconfirmed.",
            f"Bullish base case ↑: {confirmation} at {level:.6g}, followed by a successful retest. Modelled 2R target: {target:.6g} at a {level:.6g} entry.",
            f"Invalidation ↓: a close below {support:.6g}. Recalculate reward/risk after spread and fees.",
            f"Calendar check: {event}. /analysis {symbol}",
            "",
        ]
    if exposure:
        lines += [
            "",
            "EXECUTION CHECKLIST",
            "Entry: wait for a close through resistance on confirmation volume, then see whether the retest holds.",
            "Exit: the invalidation level is where the thesis fails. Recalculate reward/risk at the actual entry after fees and slippage.",
            "Wait if the move is extended, a key event is imminent, or you cannot define the loss you can absorb.",
        ]
        if kind == "crypto":
            lines += [
                "Spot: direct exposure without futures funding or leverage liquidation. Price and custody risks remain.",
                "Perpetuals: check funding, mark price, margin and liquidation. Skip leverage if liquidation could happen before invalidation or costs erase the planned edge.",
                "CFTC: https://www.cftc.gov/LearnAndProtect/AdvisoriesAndArticles/understand_risks_of_virtual_currency.html",
            ]
        else:
            lines += [
                "Cash: pay the full price and account for earnings gaps.",
                "Margin: include interest, margin requirements and forced-sale risk. Skip margin if forced liquidation could happen before invalidation or costs erase the planned edge.",
                "SEC: https://www.investor.gov/introduction-investing/general-resources/news-alerts/alerts-bulletins/investor-bulletins-29",
            ]
    lines.append("Prices: https://finance.yahoo.com/markets/ · Completed daily candles.")
    if kind == "forex":
        reference = ecb_forex_reference(refresh_window)
        if reference:
            lines.append(reference)
        lines.append("Macro: https://fred.stlouisfed.org/ · EUR reference: https://www.ecb.europa.eu/stats/policy_and_exchange_rates/euro_reference_exchange_rates/html/index.en.html")
    elif kind == "stocks":
        lines.append("Company filings: https://www.sec.gov/edgar/search/")
    else:
        lines.append("Market and liquidity cross-check: https://www.coingecko.com/")
    return "\n".join(lines)


COMMAND_ALIASES = {
    '/morning': '/poranek', '/analysis': '/analiza', '/sentiment': '/sentyment',
    '/market': '/rynek', '/stocks': '/akcje', '/crypto': '/krypto',
    '/newcoins': '/nowe', '/method': '/metoda',
}


def response_text(command, argument=''):
    command = COMMAND_ALIASES.get(command, command)
    if command == '/start':
        return (
            "RealYield Radar · Market research for better-informed decisions\n\n"
            "Before you enter a trade, see what the data says, what would confirm the setup, "
            "and what would make you walk away. Each decision brief separates market facts "
            "from interpretation and shows the upside and downside at the quoted price when both can be measured.\n\n"
            "Use /decision for all markets, or /decision stocks, /decision crypto or /decision forex "
            "for one market, or add a ticker for a decision brief. "
            "Use /hot stocks or /hot crypto to compare breakout plans and the risks of leverage, or /morning for the wider market.\n\n"
            "See all commands with /help."
        )
    if command == '/decision':
        selection = argument.strip()
        if not selection:
            with ThreadPoolExecutor(max_workers=3) as executor:
                reports = executor.map(
                    lambda market: setup_report(market, candidate_limit=2),
                    SETUP_UNIVERSES,
                )
                return "\n\n".join(reports)
        if selection.lower() in (*SETUP_UNIVERSES, "akcje", "krypto"):
            return setup_report(selection)
        return asset_analysis(selection, decision=True)
    if command in ('/setup', '/hot'):
        return setup_report(argument, exposure=command == '/hot')
    if command == '/poranek':
        return morning_report()
    if command == '/analiza':
        return asset_analysis(argument.strip())
    if command == '/sentyment':
        return sentiment_report()
    if command in MARKET_GROUPS:
        return market_report(command)
    if command == "/news":
        return market_news()
    if command in ("/krypto", "/nowe"):
        return crypto_report(new_coins=command == "/nowe")
    if command == "/metoda":
        filters = load_config(CONFIG_PATH)["filters"]
        return (
            f"Filters: TVL of at least {format_usd(filters['min_tvl_usd'])}, "
            f"APY {filters['min_apy_pct']}–{filters['max_apy_pct']}%, "
            f"minimum base share of APY {filters['min_base_share_ratio']:.0%}.\n"
            "The ranking uses reported TVL, yield and impermanent-loss data. "
            "Monitor smart-contract, depeg, "
            "liquidity and yield risks. APY varies."
        )
    if command != "/radar":
        return HELP
    try:
        filters = load_config(CONFIG_PATH)["filters"]
        pools = filter_opportunities(fetch_yield_pools(timeout=10), filters)
    except (OSError, ValueError, TypeError):
        return "DefiLlama data is temporarily unavailable. Try again later."
    if not pools:
        return "No DefiLlama pools currently match the filters."
    lines = ["RealYield Radar · DefiLlama data", "Source update time unknown. APY may have changed.", ""]
    for index, pool in enumerate(pools[:5], start=1):
        lines.append(
            f"{index}. {pool['project'][:100]} / {pool['chain'][:60]} "
            f"({pool['symbol'][:100]})\n"
            f"APY {pool['apy_total']}% · base {pool['apy_base']}% · "
            f"TVL {format_usd(pool['tvl_usd'])}"
        )
    return "\n".join(lines + ["", "APY varies. Source: https://defillama.com/yields"])


BOT_COMMANDS = [
    ("start", "Open RealYield Radar and refresh the menu"),
    ("decision", "Breakout scan for stocks, crypto and Forex — or add a ticker"),
    ("hot", "Breakout plans — add stocks or crypto"),
    ("analysis", "Trend and price levels — add a ticker"),
    ("setup", "Breakout shortlist — add stocks or crypto"),
    ("morning", "Macro briefing and risk calendar"),
    ("market", "ETF and VIX dashboard"),
    ("stocks", "US stock watchlist"),
    ("crypto", "BTC, ETH and SOL market snapshot"),
    ("sentiment", "Crypto sentiment, funding and BTC dominance"),
    ("newcoins", "New crypto catalogue entries"),
    ("news", "Market headlines"),
    ("radar", "DeFi yield radar"),
    ("method", "DeFi filters and risks"),
    ("help", "List commands and usage examples"),
]


def refresh_command_menu(chat_id):
    bot_token = os.environ.get("TELEGRAM_BOT_TOKEN")
    if not bot_token:
        return False
    payload = {
        "commands": [{"command": name, "description": desc} for name, desc in BOT_COMMANDS],
        "scope": {"type": "chat", "chat_id": chat_id},
    }
    request = urllib.request.Request(
        f"https://api.telegram.org/bot{bot_token}/setMyCommands",
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(request, timeout=5) as response:
            result = json.load(response)
        return result.get("ok") is True and result.get("result") is True
    except (OSError, ValueError):
        return False


def format_telegram_reply(reply):
    now = datetime.now(WARSAW)
    formatted = [f"🕒 <b>Generated: {now:%a, %d.%m.%Y · %H:%M %Z}</b> (Warsaw)", ""]
    for line in reply.split("\n"):
        safe_line = escape(line, quote=False)
        if line.startswith("BREAKOUT SCAN"):
            icon = {"STOCKS": "📊", "CRYPTO": "🪙", "FOREX": "💱"}[line.split()[-1]]
            safe_line = f"{icon} <b>{safe_line}</b>"
        elif " · FACTS (" in line or line.endswith(" · DECISION BRIEF"):
            safe_line = f"🔎 <b>{safe_line}</b>"
        elif line in ("INTERPRETATION", "EXECUTION CHECKLIST", "RISK RADAR", "KEY EVENTS"):
            safe_line = f"<b>{safe_line}</b>"
        elif line.startswith(("FACTS", "MACRO PULSE", "RealYield Radar ·")):
            label, separator, detail = line.partition(":")
            safe_line = f"<b>{escape(label, quote=False)}</b>{separator}{escape(detail, quote=False)}"
        elif line.startswith(("🟢 ", "🟡 ", "WAIT ", "WAIT FOR A RETEST ", "WATCH ")):
            icon = "🟡 " if not line.startswith(("🟢 ", "🟡 ")) else ""
            safe_line = f"{icon}<b>{safe_line}</b>"
        elif line.startswith(("Bullish base case ↑:", "Invalidation ↓:")):
            label, detail = safe_line.split(":", 1)
            icon = "🎯" if line.startswith("Bullish") else "🔴"
            safe_line = f"{icon} <b>{label}:</b>{detail}"
        elif line.startswith("/") and " — " in line:
            commands, detail = safe_line.split(" — ", 1)
            safe_line = f"<b>{commands}</b> — {detail}"
        formatted.append(safe_line)
    footer = f"\n\n<i>{escape(DISCLAIMER)}</i>"
    if len("\n".join(formatted) + footer) > 4000:
        note = "\n\nReport shortened. Request one market for details."
        while len(formatted) > 2 and len("\n".join(formatted) + note + footer) > 4000:
            formatted.pop()
        footer = note + footer
    return "\n".join(formatted) + footer


class handler(BaseHTTPRequestHandler):
    def send_json(self, status, payload):
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        configured = bool(os.environ.get("TELEGRAM_WEBHOOK_SECRET"))
        self.send_json(200 if configured else 503, {"configured": configured})

    def register_webhook(self, secret):
        bot_token = os.environ.get("TELEGRAM_BOT_TOKEN")
        if not bot_token:
            self.send_json(503, {"registered": False, "reason": "token_missing"})
            return
        webhook_url = "https://real-yield-radar.vercel.app/api/telegram"
        try:
            def telegram_api(method, data=None):
                payload = json.dumps(data).encode("utf-8") if data is not None else None
                request = urllib.request.Request(
                    f"https://api.telegram.org/bot{bot_token}/{method}",
                    data=payload,
                    headers={"Content-Type": "application/json"},
                )
                with urllib.request.urlopen(request, timeout=7) as result:
                    return json.load(result)

            account = telegram_api("getMe")
            if account.get("result", {}).get("username", "").lower() != "realyieldradarglobalbot":
                self.send_json(409, {"registered": False, "reason": "bot_username_mismatch"})
                return
            registration = telegram_api("setWebhook", {
                "url": webhook_url,
                "secret_token": secret,
                "allowed_updates": ["message"],
            })
            current = telegram_api("getWebhookInfo").get("result", {})
            registered = registration.get("ok") is True and current.get("url") == webhook_url
        except HTTPError as error:
            self.send_json(502, {"registered": False, "telegram_http_status": error.code})
            return
        except (OSError, ValueError):
            self.send_json(502, {"registered": False, "reason": "telegram_connection_failed"})
            return
        self.send_json(200 if registered else 502, {
            "registered": registered,
            "pending_updates": current.get("pending_update_count"),
        })

    def do_POST(self):
        expected = os.environ.get("TELEGRAM_WEBHOOK_SECRET")
        token = self.headers.get("X-Telegram-Bot-Api-Secret-Token", "")
        if not expected or not hmac.compare_digest(token.encode(), expected.encode()):
            self.send_json(403, {})
            return
        if self.headers.get("X-RealYield-Register") == "1":
            self.register_webhook(expected)
            return
        try:
            length = int(self.headers.get("Content-Length", "0"))
            if not 0 < length <= 262144:
                raise ValueError("Invalid body length")
            update = json.loads(self.rfile.read(length))
        except (ValueError, UnicodeError):
            self.send_json(400, {})
            return
        message = update.get("message") if isinstance(update, dict) else None
        chat = message.get("chat") if isinstance(message, dict) else None
        text = message.get("text") if isinstance(message, dict) else None
        if not isinstance(chat, dict) or chat.get("type") != "private" or not isinstance(chat.get("id"), int):
            self.send_json(200, {})
            return
        if not isinstance(text, str) or not text.startswith("/"):
            self.send_json(200, {})
            return
        words = text.split(maxsplit=1)
        command = words[0].split("@", 1)[0].lower()
        argument = words[1] if len(words) > 1 else ""
        sender = message.get("from") or {}
        uid = chat["id"]
        if not isinstance(sender, dict) or sender.get("id") != uid or sender.get("is_bot") or uid <= 0:
            self.send_json(200, {})
            return
        if command == "/stats":
            reply = bot_stats.admin_report(uid)
            self.send_json(200, {"method": "sendMessage", "chat_id": uid, "text": reply,
                                 "protect_content": True})
            return
        if command == "/privacy":
            self.send_json(200, {"method": "sendMessage", "chat_id": uid, "text": bot_stats.PRIVACY})
            return
        canonical = COMMAND_ALIASES.get(command, command)
        allowed = {COMMAND_ALIASES.get("/" + key, "/" + key): key for key, _ in BOT_COMMANDS}
        allowed["/menu"] = "menu"
        if canonical in allowed and not bot_stats.is_admin(uid):
            try:
                bot_stats.record(uid, allowed[canonical], update.get("update_id"), message.get("date"))
            except Exception as exc:
                print("stats write failed", type(exc).__name__, getattr(exc, "code", ""))
        reply = response_text(command, argument)
        if command in ("/start", "/help"):
            reply += "\n\n" + ("/stats — administrator" if bot_stats.is_admin(uid) else bot_stats.PRIVACY)
        if command in ("/start", "/menu"):
            updated = refresh_command_menu(chat["id"])
            if command == "/menu":
                reply = "Command menu updated. Open the Telegram menu or type / to see the list." if updated else (
                    "Could not refresh the Telegram menu. You can still type the commands directly."
                )
                reply += "\n\n" + HELP
        self.send_json(200, {
            "method": "sendMessage",
            "chat_id": chat["id"],
            "text": format_telegram_reply(reply),
            "parse_mode": "HTML",
            "link_preview_options": {"is_disabled": True},
        })
