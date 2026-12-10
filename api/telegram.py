"""Private-chat webhook for the free RealYield Radar Telegram bot."""

import hmac
import json
import os
import urllib.request
from http.server import BaseHTTPRequestHandler
from pathlib import Path
from urllib.error import HTTPError

from src.radar import fetch_yield_pools, filter_opportunities, format_usd, load_config

CONFIG_PATH = Path(__file__).resolve().parents[1] / "config.json"
HELP = (
    "RealYield Radar · darmowy bot\n"
    "/radar — do 5 pul z bieżących danych DefiLlama\n"
    "/metoda — kryteria selekcji i ryzyka\n"
    "/help — lista poleceń"
)


def response_text(command):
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
