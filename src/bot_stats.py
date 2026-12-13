"""Private, idempotent command events. No Telegram names, raw IDs or arguments."""
from collections import Counter
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo
from urllib.parse import urlencode
from urllib.request import Request, urlopen
import hmac
import json
import os
import re
import time

WARSAW = ZoneInfo("Europe/Warsaw")
PREFIX = "radar/v1/"
API = "https://vercel.com/api/blob"
PRIVACY = ("Usage stats: we store a pseudonymous account code, command name and time "
           "in private storage to count active users. No names or command arguments. "
           "Admin activity is excluded.")


def is_admin(uid):
    return str(uid) == os.environ.get("TELEGRAM_ADMIN_ID", "").strip()


def blob(params, write=False):
    headers = {"Authorization": "Bearer " + os.environ["BLOB_READ_WRITE_TOKEN"],
               "X-Api-Version": "13"}
    parts = os.environ["BLOB_READ_WRITE_TOKEN"].split("_")
    if len(parts) >= 5:
        headers["X-Vercel-Blob-Store-Id"] = parts[3]
    if write:
        headers.update({"X-Vercel-Blob-Access": "private", "X-Add-Random-Suffix": "0",
                        "X-Allow-Overwrite": "1", "X-Content-Type": "application/json"})
    req = Request(API + "/?" + urlencode(params), headers=headers,
                  data=b"{}" if write else None, method="PUT" if write else "GET")
    with urlopen(req, timeout=3) as response:
        return json.load(response)


def digest(value):
    key = os.environ["TELEGRAM_WEBHOOK_SECRET"].encode()
    return hmac.digest(key, ("radar-v1:" + value).encode(), "sha256").hex()[:32]


def record(uid, command, update_id, stamp):
    if is_admin(uid) or not os.getenv("TELEGRAM_ADMIN_ID","").strip().isdigit():
        return
    if type(update_id) is not int or type(stamp) is not int:
        return
    if not re.fullmatch("[a-z]{2,20}", command):
        return
    user = digest("user:" + str(uid))
    event = digest("update:" + str(update_id))
    path = f"{PREFIX}{stamp}/{user}/{command}/{event}.json"
    if blob({"pathname": path}, True).get("pathname") != path:
        raise ValueError("unexpected storage response")


def events():
    params = {"prefix": PREFIX, "limit": 1000}
    deadline = time.monotonic() + 16
    while True:
        if time.monotonic() >= deadline:
            raise TimeoutError()
        page = blob(params)
        for obj in page["blobs"]:
            stamp, user, command, _ = obj["pathname"].removeprefix(PREFIX).split("/")
            yield datetime.fromtimestamp(int(stamp), timezone.utc), user, command
        if not page["hasMore"]:
            break
        params["cursor"] = page["cursor"]


def report(rows, now):
    first, last = {}, {}
    counts = Counter()
    today = now.astimezone(WARSAW).date()
    for at, user, cmd in rows:
        first[user] = min(at, first.get(user, at))
        last[user] = max(at, last.get(user, at))
        if now - timedelta(days=7) < at <= now:
            counts[cmd] += 1
    def active(days):
        return sum(now - timedelta(days=days) < at <= now for at in last.values())
    def new(days):
        return sum(now - timedelta(days=days) < at <= now for at in first.values())
    daily = sum(at.astimezone(WARSAW).date() == today for at in first.values())
    top = " · ".join(f"/{k} ({v})" for k,v in counts.most_common(5)) or "brak"
    week = new(7)
    return (f"📊 RealYield Radar · statystyki prywatne\n"
            f"Konta od uruchomienia pomiaru: {len(first)}\n"
            f"Nowe dzisiaj (Warszawa): {daily}\n"
            f"Aktywne 24 h: {active(1)} · 7 dni: {active(7)} · 30 dni: {active(30)}\n"
            f"Nowe konta w 7 dni: {week} · poprzednie 7 dni: {new(14)-week}\n"
            f"Komendy w 7 dni: {sum(counts.values())}\nNajczęstsze: {top}\n"
            "Liczymy konta używające komend. Administrator jest pomijany. "
            "Okresy sprzed wdrożenia nie mają danych.")


def admin_report(uid):
    if not is_admin(uid):
        return "Private command. Use /help."
    try:
        now = datetime.now(timezone.utc)
        return now.astimezone(WARSAW).strftime("%d.%m.%Y %H:%M %Z\n") + report(events(), now)
    except Exception as exc:
        print("stats read failed", type(exc).__name__, getattr(exc,"code",""))
        return "Statystyki chwilowo niedostępne. Nie udało się odczytać danych."
