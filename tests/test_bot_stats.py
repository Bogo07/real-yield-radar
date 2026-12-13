import os, io, json, unittest
from unittest.mock import patch
from datetime import datetime, timezone, timedelta
from api import telegram
from src import bot_stats as stats


@patch.dict(os.environ, TELEGRAM_ADMIN_ID="42", TELEGRAM_WEBHOOK_SECRET="mock")
class StatsTest(unittest.TestCase):
    def send(self, user, text, sender=None):
        msg = {"update_id": 321, "message": {"text": text, "date": 1797192441,
               "from": {"id": sender or user}, "chat": {"type":"private", "id": user}}}
        data = json.dumps(msg).encode()
        h = object.__new__(telegram.handler)
        h.headers = {"Content-Length":str(len(data)), "X-Telegram-Bot-Api-Secret-Token":"mock"}
        h.rfile = io.BytesIO(data)
        h.send_json = lambda code, payload: setattr(h, "result", payload)
        h.do_POST()
        return h.result

    def test_isolation(self):
        with patch.object(stats,"blob") as call:
            self.send(42, "/help")
            self.assertNotIn("Aktywne", self.send(55,"/stats")["text"])
            self.assertEqual(self.send(42, "/stats", 46), {})
            self.send(54, "/privacy")
            self.send(54, "/unknown")
            call.assert_not_called()

    def test_retries_and_admin(self):
        store = {}
        def fake(params, write=False):
            if write:
                store[params["pathname"]] = params
                return params
            return {"blobs":list(store.values()), "hasMore":False}
        with patch.object(stats, "blob", fake):
            for _ in range(2):
                self.send(123456789, "/help private-text")
            self.assertEqual(len(store),1)
            self.assertNotIn("private-text", str(store))
            self.assertNotIn("123456789", str(store))
            result = self.send(42,"/stats")
            self.assertTrue(result["protect_content"])
            self.assertIn("pomiaru: 1",result["text"])

    def test_windows(self):
        now=datetime(2026,12,13,23,15,tzinfo=timezone.utc)
        rows=[(now-timedelta(hours=h),u,"help") for h,u in [(0,1),(1,2),(4,2),(48,3),(200,4),(750,5)]]
        report=stats.report(rows,now)
        for line in ["pomiaru: 5","(Warszawa): 1","24 h: 2","7 dni: 3","30 dni: 4","poprzednie 7 dni: 1","/help (4)"]:
            self.assertIn(line,report)

    def test_pagination(self):
        pages=[{"blobs":[],"hasMore":True,"cursor":"abc"},{"blobs":[],"hasMore":False}]
        with patch.object(stats,"blob",side_effect=pages) as call:
            self.assertEqual(list(stats.events()),[])
            self.assertEqual(call.call_args.args[0]["cursor"],"abc")

    def test_outage(self):
        with patch.object(stats,"blob",side_effect=TimeoutError()):
            self.assertIn("RealYield",self.send(10,"/help")["text"])
            self.assertIn("niedostępne",self.send(42,"/stats")["text"])
