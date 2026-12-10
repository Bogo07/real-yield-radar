"""Private-chat webhook for the free RealYield Radar Telegram bot."""

import hmac
import json
import os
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


def market_news():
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
            if title and link.startswith("https://www.marketwatch.com/") and now - timedelta(days=3) <= published <= now:
                headlines.append(f"• {title[:250]}\n{link[:450]}")
            if len(headlines) == 4:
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


def response_text(command):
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
        command = text.split(maxsplit=1)[0].split("@", 1)[0].lower()
        self.send_json(200, {
            "method": "sendMessage",
            "chat_id": chat["id"],
            "text": response_text(command),
            "link_preview_options": {"is_disabled": True},
        })
