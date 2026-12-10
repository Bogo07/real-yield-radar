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
from http.server import BaseHTTPRequestHandler
from pathlib import Path
from urllib.error import HTTPError

from src.radar import fetch_yield_pools, filter_opportunities, format_usd, load_config

CONFIG_PATH = Path(__file__).resolve().parents[1] / "config.json"
HELP = (
    "RealYield Radar · darmowy bot\n"
    "/radar — do 5 pul z bieżących danych DefiLlama\n"
    "/poranek — podsumowanie makro i wydarzeń\n"
    "/analiza [ticker] — trend i strefy decyzyjne\n"
    "/setup akcje | krypto — kandydaci do wybicia i strefy\n"
    "/sentyment — Fear & Greed, funding i dominacja BTC\n"
    "/rynek — indeksy, ETF-y i VIX\n"
    "/akcje — lista obserwacyjna i filtr trendu\n"
    "/news — nagłówki rynkowe\n"
    "/krypto — BTC, ETH i SOL\n"
    "/nowe — nowe wpisy w katalogu krypto\n"
    "/metoda — kryteria selekcji i ryzyka\n"
    "/help — lista poleceń"
)


MARKET_GROUPS = {
    "/rynek": {"SPY": "S&P 500", "QQQ": "Nasdaq-100", "VT": "Akcje globalne", "^VIX": "Zmienność VIX"},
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
    title = "Rynek · ostatnie zamknięte sesje" if command == "/rynek" else "Akcje · lista obserwacyjna USA"
    lines = [title, ""]
    with ThreadPoolExecutor(max_workers=len(group)) as executor:
        reports = list(executor.map(daily_prices, group))
    for (symbol, name), prices in zip(group.items(), reports):
        if prices is None:
            lines.append(f"{symbol} · {name}: brak świeżych danych")
            continue
        date, last = prices[-1]
        change = (last / prices[-2][1] - 1) * 100
        sma50 = sum(price for _, price in prices) / 50
        distance = (last / sma50 - 1) * 100
        lines.append(f"{symbol} · {name}: {last:.2f} ({change:+.2f}% sesja, {date:%d.%m})")
        if symbol != "^VIX":
            signal = "poczekaj na poprawę trendu" if distance < 0 else (
                "poczekaj na spokojniejsze wejście" if distance > 8 else "obserwuj, sprawdź wycenę i ryzyko"
            )
            lines.append(f"  {distance:+.1f}% od średniej 50 sesji · {signal}")
    if not any(reports):
        return "\n".join(lines + ["", "Brak podstaw do oceny rynku. Spróbuj ponownie później."])
    lines += [
        "",
        "Filtr trendu: poniżej średniej 50 sesji → poczekaj; ponad 8% powyżej → nie goń wzrostu. "
        "To obserwacja techniczna. Przed decyzją sprawdź wyniki, wycenę i kalendarz.",
        "Źródło: https://finance.yahoo.com/markets/ · Kursy w USD, VIX w punktach.",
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
                headlines.append(f"• {title[:250]}\n{link[:450]}")
            if len(headlines) == limit:
                break
        if headlines:
            return "Wiadomości rynkowe · MarketWatch (EN)\n\n" + "\n\n".join(headlines)
    except (OSError, ET.ParseError, ValueError, TypeError, OverflowError):
        pass
    return "Brak świeżych nagłówków MarketWatch. https://www.marketwatch.com/"


def crypto_report(new_coins=False):
    if new_coins:
        source = "https://api.coinpaprika.com/v1/coins"
        fallback = "Nie udało się pobrać nowych notowań. https://coinpaprika.com/"
    else:
        source = (
            "https://api.coingecko.com/api/v3/coins/markets"
            "?vs_currency=usd&ids=bitcoin,ethereum,solana&price_change_percentage=24h,7d"
        )
        fallback = "Dane CoinGecko są chwilowo niedostępne. https://www.coingecko.com/"
    try:
        request = urllib.request.Request(source, headers={"Accept": "application/json"})
        with urllib.request.urlopen(request, timeout=7) as result:
            data = json.load(result)
        if not isinstance(data, list):
            return fallback
        if new_coins:
            candidates = [coin for coin in data if coin.get("is_active") and coin.get("is_new")]
            candidates.sort(key=lambda coin: coin.get("rank") or 10**9)
            lines = ["Krypto · nowe pozycje w katalogu CoinPaprika", ""]
            for coin in candidates[:6]:
                lines.append(
                    f"• {coin['symbol'][:22]} · {coin['name'][:80]}\n"
                    f"https://coinpaprika.com/coin/{quote(coin['id'], safe='-')}/"
                )
            if not candidates:
                lines.append("Źródło obecnie nie oznacza żadnych aktywnych pozycji jako nowe.")
            lines += [
                "",
                "Oznaczenie źródła dotyczy katalogu, a data emisji może być inna.",
                "Poczekaj, jeśli nie możesz zweryfikować kontraktu, płynności i harmonogramu odblokowania tokenów.",
            ]
            return "\n".join(lines)
        lines = ["Krypto · BTC, ETH i SOL · USD", ""]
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
            signal = "poczekaj na mniejszą zmienność" if abs(change) >= 5 else "obserwuj trend i płynność"
            lines.append(
                f"• {coin['symbol'].upper()} · ${price:,.2f} · 24 h {change:+.1f}% · 7 dni {week:+.1f}%\n"
                f"  {updated:%d.%m %H:%M} UTC · {signal}"
            )
        if len(lines) == 2:
            return fallback
        lines += [
            "",
            "Próg obserwacyjny: ruch o co najmniej 5% w 24 h oznacza większą zmienność.",
            "Źródło: https://www.coingecko.com/",
        ]
        return "\n".join(lines)
    except (OSError, ValueError, TypeError, KeyError, AttributeError, OverflowError):
        return fallback


DISCLAIMER = "Analiza ma charakter edukacyjny i nie stanowi rekomendacji inwestycyjnej."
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


def asset_analysis(raw_symbol):
    label = raw_symbol.upper().removeprefix("$")
    if not re.fullmatch(r"[A-Z0-9][A-Z0-9.^=-]{0,20}", label):
        return "Użycie: /analiza NVDA, /analiza BTC lub /analiza XAUUSD=X."
    symbol = CRYPTO.get(label, label)
    escaped = quote(symbol, safe="")
    source = f"https://finance.yahoo.com/quote/{escaped}/"
    chart = public_data(f"https://query2.finance.yahoo.com/v8/finance/chart/{escaped}?range=2y&interval=1d")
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
            return f"{symbol}: kurs {price:.6g} {currency} ({observed.astimezone(WARSAW):%d.%m %H:%M} PL). Za krótka historia do pełnej analizy.\n{source}"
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
        vol = f"{volumes[-1] / (sum(volumes[:-1]) / 19):.2f}× średniej poprzednich 19 sesji" if len(volumes) == 20 else "brak danych"
    except (KeyError, TypeError, IndexError, ValueError, OverflowError):
        return f"Brak aktualnych danych dla {symbol}. Sprawdź symbol. Krypto spoza listy wpisuj np. w formacie LINK-USD.\n{source}"
    number = lambda level: f"{level:.6g}"
    clock = observed.astimezone(WARSAW)
    catalysts = ("sprawdź terminy odblokowań, płynność i komunikaty projektu" if symbol.endswith("-USD")
                 else "sprawdź termin wyników, prognozy zarządu i kalendarz makro")
    return (
        f"{symbol} · {currency}\n\n"
        f"FAKTY · {clock:%d.%m %H:%M} PL\n"
        f"Kurs {number(price)} · SMA50 {number(sma50)} · SMA200 {number(sma200)}\n"
        f"RSI(14) {rsi:.1f} · wolumen ostatniej zamkniętej sesji {vol}.\n\n"
        "INTERPRETACJA\n"
        f"Trend: kurs {'powyżej' if price >= sma50 else 'poniżej'} SMA50 i "
        f"{'powyżej' if price >= sma200 else 'poniżej'} SMA200.\n"
        f"Potencjalne wejście: {number(support)}–{number(support*1.01)}, po potwierdzeniu obrony wsparcia.\n"
        f"Potencjalna realizacja: {number(resistance*.99)}–{number(resistance)}, okolice oporu.\n"
        f"Scenariusz bazowy ↑: obrona wsparcia i zamknięcie powyżej {number(resistance)} otwierają scenariusz kontynuacji.\n"
        f"Negacja ↓: zamknięcie poniżej {number(support)} unieważnia tezę. "
        "To poziom analityczny, a wykonanie zlecenia może nastąpić po innej cenie.\n"
        f"Katalizatory i ryzyka: {catalysts}. Poziomy pochodzą z 20 zakończonych sesji.\n{source}"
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
    facts = ["FAKTY"]
    try:
        item = fear["data"][0]
        date = datetime.fromtimestamp(int(item["timestamp"]), timezone.utc)
        value = int(item["value"])
        if 0 <= value <= 100 and timedelta(0) <= now-date <= timedelta(days=2):
            score = value
            facts.append(f"Fear & Greed: {score}/100 ({date:%d.%m}, Alternative.me).")
    except (KeyError, TypeError, ValueError, IndexError, OverflowError):
        pass
    try:
        item = funding[-1]
        date = datetime.fromtimestamp(int(item["fundingTime"]) / 1000, timezone.utc)
        value = float(item["fundingRate"]) * 100
        if math.isfinite(value) and timedelta(0) <= now-date <= timedelta(hours=18):
            rate = value
            facts.append(f"BTCUSDT funding Binance: {rate:+.4f}% za ostatni okres ({date:%d.%m %H:%M} UTC).")
    except (KeyError, TypeError, ValueError, IndexError, OverflowError):
        pass
    try:
        row = global_data["data"]
        updated = datetime.fromtimestamp(row["updated_at"], timezone.utc)
        dominance = float(row["market_cap_percentage"]["btc"])
        if 0 <= dominance <= 100 and timedelta(0) <= now-updated <= timedelta(hours=6):
            facts.append(f"Dominacja BTC: {dominance:.1f}% ({updated:%d.%m %H:%M} UTC, CoinGecko).")
    except (KeyError, TypeError, ValueError, OverflowError):
        pass
    facts += [
        f"Brak świeżych danych: {', '.join(k for k, v in [('Fear & Greed', score), ('funding', rate)] if v is None)}."
    ] if score is None or rate is None else []
    if score is None and rate is None:
        return "\n".join(facts + ["Za mało danych do oceny przegrzania."])
    overheated = score is not None and rate is not None and score >= 75 and rate >= .03
    interpretation = ("Oba wskaźniki wskazują na podwyższone ryzyko przegrzania." if overheated else
                      "Bieżące wartości nie potwierdzają przegrzania według jednoczesnego progu 75/100 i +0,03%." if score is not None and rate is not None else
                      "Dostępny jest tylko jeden z dwóch wskaźników potrzebnych do oceny przegrzania.")
    return "\n".join(facts + [
        "", "INTERPRETACJA", interpretation,
        "Scenariusz bazowy ↑: odbicie podtrzymane przez popyt spot i stabilny funding.",
        "Negacja ↓: utrata wsparcia BTC z rosnącą zmiennością. Użyj /analiza BTC, aby sprawdzić poziom.",
        "Źródła: https://alternative.me/crypto/fear-and-greed-index/ · https://www.binance.com/en/futures/BTCUSDT · https://www.coingecko.com/",
    ])


def bls_today():
    url = "https://www.bls.gov/schedule/news_release/bls.ics"
    calendar = public_data(url, decode=lambda raw: raw.decode("utf-8"))
    if not calendar:
        return "Kalendarz BLS chwilowo niedostępny."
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
        return "Dziś brak publikacji w odczytanym kalendarzu BLS."
    return "Dziś według BLS\n" + "\n".join(f"• {local:%H:%M} PL — {title}" for local, title in sorted(releases)[:3])


def morning_report():
    with ThreadPoolExecutor(max_workers=4) as executor:
        dollar, stocks, bitcoin, calendar = executor.map(
            lambda task: task(), (lambda: daily_prices("DX-Y.NYB"), lambda: daily_prices("SPY"),
                                  lambda: daily_prices("BTC-USD"), bls_today)
        )

    def move(label, rows):
        if not rows:
            return f"{label}: brak świeżego odczytu"
        day, last = rows[-1]
        return f"{label}: {last:.2f} ({last/rows[-2][1]-1:+.2%}, {day:%d.%m})"

    observed = ""
    if dollar and bitcoin:
        days = sorted(set(dict(dollar)) & set(dict(bitcoin)))
        if len(days) >= 2:
            previous, latest = days[-2:]
            dxy, btc = dict(dollar), dict(bitcoin)
            observed = (
                f"Między {previous:%d.%m} a {latest:%d.%m} DXY {dxy[latest]/dxy[previous]-1:+.2%}, "
                f"BTC {btc[latest]/btc[previous]-1:+.2%}. To współwystępowanie ruchów; godziny zamknięcia mogą się różnić.\n"
            )
    return (
        "PULS MAKRO · FAKTY\n"
        f"{move('DXY', dollar)} · {move('SPY / S&P 500', stocks)}.\n"
        f"{observed}"
        "\nINTERPRETACJA\n"
        "Scenariusz bazowy ↑: słabszy dolar i utrzymanie wsparcia na akcjach sprzyjają sentymentowi.\n"
        "Negacja ↓: umocnienie DXY razem z wybiciem dołem na SPY zwiększa ryzyko dla tech i krypto. "
        "Same kursy nie ustalają przyczyny ruchu.\n"
        "\nKLUCZOWE WYDARZENIA\n"
        "Dostępne dane nie potwierdzają, które wydarzenia przesunęły kapitał w ostatnich 24 h. "
        "Najnowsze nagłówki są dostępne pod /news.\n"
        f"\nRADAR RYZYKA\n{calendar}\n"
        "Kalendarze: https://www.bls.gov/schedule/ · https://www.federalreserve.gov/monetarypolicy/fomccalendars.htm\n"
        "Kursy: https://finance.yahoo.com/markets/"
    )


SETUP_UNIVERSES = {
    "akcje": ("NVDA", "MSFT", "GOOGL", "AMZN", "META", "JPM", "XOM"),
    "krypto": ("BTC-USD", "ETH-USD", "SOL-USD", "XRP-USD", "ADA-USD", "LINK-USD", "AVAX-USD"),
}


def scan_candidate(symbol):
    escaped = quote(symbol, safe="")
    chart = public_data(f"https://query2.finance.yahoo.com/v8/finance/chart/{escaped}?range=3mo&interval=1d")
    try:
        result = chart["chart"]["result"][0]
        meta = result["meta"]
        zone = ZoneInfo(meta.get("exchangeTimezoneName") or "UTC")
        now = datetime.now(zone)
        quotes = result["indicators"]["quote"][0]
        bars = []
        for stamp, close, high, low, volume in zip(result["timestamp"], quotes["close"], quotes["high"], quotes["low"], quotes["volume"]):
            date = datetime.fromtimestamp(stamp, zone).date()
            if date < now.date() and all(isinstance(x, (int, float)) and math.isfinite(x) and x > 0 for x in (close, high, low, volume)):
                bars.append((date, close, high, low, volume))
        if len(bars) < 50 or (now.date() - bars[-1][0]).days > 5:
            return None
        day, close, _, _, volume = bars[-1]
        previous = bars[-21:-1]
        resistance = max(row[2] for row in previous)
        support = min(row[3] for row in bars[-6:-1])
        sma50 = sum(row[1] for row in bars[-50:]) / 50
        volume_ratio = volume / (sum(row[4] for row in previous) / 20)
        distance = close / resistance - 1
        risk = (resistance-support) / resistance
        eligible = close >= sma50 and -.04 <= distance <= .03 and .005 <= risk <= .12
        return (symbol, day, close, resistance, support, volume_ratio, distance, eligible, meta["currency"])
    except (KeyError, TypeError, IndexError, ValueError, OverflowError):
        return None


def setup_report(argument):
    kind = argument.strip().lower()
    if kind not in SETUP_UNIVERSES:
        return "Użycie: /setup akcje albo /setup krypto."
    with ThreadPoolExecutor(max_workers=7) as executor:
        scans = list(executor.map(scan_candidate, SETUP_UNIVERSES[kind]))
    available = [row for row in scans if row is not None]
    candidates = [row for row in available if row[7]]
    candidates.sort(key=lambda row: (row[6] >= 0 and row[5] >= 1.5, row[5], -abs(row[6])), reverse=True)
    lines = [f"SKAN WYBICIA · {kind.upper()}",
             f"FAKTY: poprawne dane dla {len(available)} z {len(scans)} obserwowanych symboli.",
             "Filtr: kurs ≥ SMA50, w zasięgu od −4% do +3% od maksimum 20 wcześniejszych sesji, ryzyko modelowe 0,5–12%.", ""]
    if not candidates:
        lines += ["INTERPRETACJA: poczekaj. Żaden dostępny symbol nie spełnia kompletu warunków."]
    for symbol, day, close, level, support, volume, distance, _, currency in candidates[:4]:
        target = level + 2 * (level-support)
        confirmed = distance >= 0 and volume >= 1.5
        lines += [
            f"{symbol} · FAKTY ({day:%d.%m}): {close:.6g} {currency} · opór {level:.6g} · wolumen {volume:.2f}× średniej 20 sesji.",
            "INTERPRETACJA: " + ("wybicie potwierdzone według filtra, obserwuj retest." if confirmed else "obserwuj, warunek wejścia jeszcze niepotwierdzony."),
            f"Bazowy ↑: zamknięcie na/powyżej {level:.6g} przy wolumenie ≥1,5×, potem obrona poziomu. Modelowy cel 2R: {target:.6g} przy wejściu {level:.6g}.",
            f"Negacja ↓: zamknięcie poniżej {support:.6g}. Jeśli kurs odjedzie ponad 3% od poziomu lub wolumen zgaśnie, poczekaj.",
            f"Przed decyzją: sprawdź {'odblokowania i płynność' if kind == 'krypto' else 'termin wyników i wycenę'}. /analiza {symbol}",
            "",
        ]
    lines.append("Źródło: https://finance.yahoo.com/markets/ · Dane dzienne. Cel 2R zależy od faktycznej ceny wejścia.")
    return "\n".join(lines)


def response_text(command, argument=''):
    if command == '/setup':
        return setup_report(argument)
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
            f"Filtry: TVL od {format_usd(filters['min_tvl_usd'])}, "
            f"APY {filters['min_apy_pct']}–{filters['max_apy_pct']}%, "
            f"udział bazowego APY od {filters['min_base_share_ratio']:.0%}.\n"
            "Ranking wykorzystuje dane dostawcy o TVL, rentowności i IL. "
            "Monitoruj ryzyko kontraktu, utraty powiązania z walutą, "
            "płynności i zmiany rentowności. APY jest zmienne."
        )
    if command != "/radar":
        return HELP
    try:
        filters = load_config(CONFIG_PATH)["filters"]
        pools = filter_opportunities(fetch_yield_pools(timeout=10), filters)
    except (OSError, ValueError, TypeError):
        return "Dane DefiLlama są chwilowo niedostępne. Spróbuj ponownie później."
    if not pools:
        return "DefiLlama nie zwróciła pul spełniających obecne kryteria."
    lines = ["RealYield Radar · dane DefiLlama", ""]
    for index, pool in enumerate(pools[:5], start=1):
        lines.append(
            f"{index}. {pool['project'][:100]} / {pool['chain'][:60]} "
            f"({pool['symbol'][:100]})\n"
            f"APY {pool['apy_total']}% · bazowe {pool['apy_base']}% · "
            f"TVL {format_usd(pool['tvl_usd'])}"
        )
    return "\n".join(lines + ["", "APY jest zmienne. Źródło: https://defillama.com/yields"])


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
        self.send_json(200, {
            "method": "sendMessage",
            "chat_id": chat["id"],
            "text": f"{response_text(command, argument)}\n\n{DISCLAIMER}",
            "link_preview_options": {"is_disabled": True},
        })
