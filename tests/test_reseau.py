"""Réseau, réponses invalides, délais, quotas et contrat Python ↔ WordPress.

Hors ligne : un petit serveur local remplace WordPress. Aucun fournisseur réel,
aucune clé. Le contrat PHP n'est vérifié que si RSB_PLUGIN_DIR pointe vers
l'extension WordPress (dossier contenant validation.php) et si php existe.
"""
import contextlib
import io
import json
import os
from pathlib import Path
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch
from urllib.parse import urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parents[1]/'rsb'))
import prix
import radar
import reseau
from reseau import NetError
from test_radar import DAY, Mock, NOW, PAIR

ENV = {"WP_URL": "https://wp.example", "WP_USER": "robot", "WP_APP_PASSWORD": "abcd SECRET efgh"}
OK = ({"protocol": 6, "live": False, "ready": True, "today": 12, "month": 2939},
      {"status": 200, "elapsed": 0.2, "ip": "192.0.2.1"})


class Server:
    """Serveur HTTP minimal : chaque scénario produit une réponse précise."""
    def __init__(self, mode):
        self.mode = mode
        self.sock = socket.socket()
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen(5)
        self.port = self.sock.getsockname()[1]
        self.thread = threading.Thread(target=self.serve, daemon=True)
        self.thread.start()

    def reply(self, status, ctype, body, extra=""):
        head = f"HTTP/1.1 {status}\r\nContent-Type: {ctype}\r\nContent-Length: {len(body)}\r\n{extra}Connection: close\r\n\r\n"
        return head.encode() + body

    def serve(self):
        while True:
            try:
                conn, _ = self.sock.accept()
            except OSError:
                return
            with conn:
                conn.settimeout(3)
                try:
                    conn.recv(65536)
                except OSError:
                    continue
                m = self.mode
                if m == "hang":
                    time.sleep(2)
                    continue
                if m == "close":
                    continue
                answers = {
                    "json": self.reply("200 OK", "application/json", b'{"protocol":6,"live":false}'),
                    "html": self.reply("200 OK", "text/html; charset=UTF-8", b"<!DOCTYPE html><title>Just a moment</title>"),
                    "list": self.reply("200 OK", "application/json", b"[1,2]"),
                    "403": self.reply("403 Forbidden", "application/json",
                                      b'{"code":"rest_forbidden","message":"Sorry, you are not allowed.","data":{"status":403}}'),
                    "301": self.reply("301 Moved", "text/html", b"", "Location: https://www.wp.example/wp-json/rsb/v6/status?x=secret\r\n"),
                }
                conn.sendall(answers[m])

    def url(self, path="/wp-json/rsb/v6/status"):
        return f"http://127.0.0.1:{self.port}{path}"

    def close(self):
        self.sock.close()


class Reseau(unittest.TestCase):
    def call(self, mode, **kw):
        srv = Server(mode)
        try:
            return reseau.request_json(srv.url(), {"a": 1}, timeout=kw.get("timeout", (2, 2)))
        finally:
            srv.close()

    def failure(self, mode, **kw):
        with self.assertRaises(NetError) as cm:
            self.call(mode, **kw)
        return cm.exception

    def test_json_ok(self):
        obj, meta = self.call("json")
        self.assertEqual((obj["protocol"], meta["status"], meta["ip"]), (6, 200, "127.0.0.1"))

    def test_html_instead_of_json(self):
        e = self.failure("html")
        self.assertEqual((e.category, e.status, e.ctype, e.sent), ("not_json", 200, "text/html", True))
        self.assertNotIn("Just a moment", str(e))

    def test_json_list(self):
        self.assertEqual(self.failure("list").category, "bad_shape")

    def test_http_error_keeps_wordpress_code(self):
        e = self.failure("403")
        self.assertEqual((e.category, e.status, e.code), ("http", 403, "rest_forbidden"))

    def test_redirect_hides_query(self):
        e = self.failure("301")
        self.assertEqual((e.category, e.status), ("redirect", 301))
        self.assertNotIn("www.wp.example", str(e))
        self.assertNotIn("secret", str(e))

    def test_read_timeout_is_marked_sent(self):
        t0 = time.monotonic()
        e = self.failure("hang", timeout=(2, 0.5))
        self.assertEqual((e.category, e.phase, e.sent), ("read_timeout", "response", True))
        self.assertLess(time.monotonic()-t0, 1.8)

    def test_server_closes_connection(self):
        e = self.failure("close")
        self.assertEqual((e.category, e.sent), ("reset", True))

    def test_connection_refused(self):
        s = socket.socket()
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
        s.close()
        with self.assertRaises(NetError) as cm:
            reseau.request_json(f"http://127.0.0.1:{port}/x", timeout=(1, 1))
        self.assertEqual((cm.exception.category, cm.exception.sent), ("connect_refused", False))

    def test_two_silent_addresses_like_the_failed_run(self):
        """Reproduit l'échec du 20/12 : 2 adresses IPv4 muettes, IPv6 sans route."""
        infos = [(socket.AF_INET6, 1, 6, "", ("2001:db8::1", 443, 0, 0)),
                 (socket.AF_INET, 1, 6, "", ("192.0.2.1", 443)),
                 (socket.AF_INET, 1, 6, "", ("192.0.2.2", 443)),
                 (socket.AF_INET6, 1, 6, "", ("2001:db8::2", 443, 0, 0))]
        order = []

        class FakeSocket:
            def __init__(self, family, *_):
                self.family = family
            def settimeout(self, t):
                pass
            def connect(self, addr):
                order.append(addr[0])
                if self.family == socket.AF_INET6:
                    raise OSError(101, "Network is unreachable")
                raise socket.timeout()
            def close(self):
                pass

        with patch.object(reseau, "_resolve", return_value=infos), patch.object(reseau.socket, "socket", FakeSocket):
            with self.assertRaises(NetError) as cm:
                reseau.request_json("https://rsb.example/wp-json/rsb/v6/status", {})
        e = cm.exception
        self.assertEqual((e.category, e.phase, e.sent), ("connect_timeout", "connect", False))
        self.assertEqual(order[:2], ["192.0.2.1", "192.0.2.2"])  # IPv4 d'abord
        self.assertEqual([r for _, r, _ in e.attempts], ["timeout", "timeout", "net_unreachable", "net_unreachable"])

    def test_dns_failure(self):
        with patch.object(reseau, "_resolve", side_effect=socket.gaierror(-2, "Name or service not known")):
            with self.assertRaises(NetError) as cm:
                reseau.request_json("https://absent.example/x")
        self.assertEqual((cm.exception.category, cm.exception.sent), ("dns", False))

    def test_https_required_outside_localhost(self):
        with self.assertRaises(NetError) as cm:
            reseau.request_json("http://wp.example/x")
        self.assertEqual(cm.exception.category, "config")


def net(category, sent, status=None):
    return NetError(category, phase="test", sent=sent, status=status)


class WordPressPolicy(unittest.TestCase):
    def run_wp(self, endpoint, effects):
        sleeps = []
        with patch.dict(os.environ, ENV), patch.object(reseau, "request_json", side_effect=effects) as call, \
                patch.object(reseau, "_sleep", sleeps.append), contextlib.redirect_stdout(io.StringIO()):
            try:
                return radar.wordpress(endpoint, {}), call.call_count, sleeps, None
            except radar.Failure as e:
                return None, call.call_count, sleeps, e

    def test_status_retried_then_ok(self):
        out, calls, sleeps, err = self.run_wp("status", [net("connect_timeout", False), net("read_timeout", True), OK])
        self.assertIsNone(err)
        self.assertEqual((out["today"], calls, sleeps), (12, 3, [5, 15]))

    def test_status_gives_up_with_category(self):
        _, calls, _, err = self.run_wp("status", [net("connect_timeout", False)]*3)
        self.assertEqual(calls, 3)
        self.assertIn("connect_timeout", str(err))
        self.assertIn("pare-feu", str(err))

    def test_status_not_retried_on_auth_error(self):
        _, calls, _, err = self.run_wp("status", [net("http", True, 401)])
        self.assertEqual(calls, 1)
        self.assertIn("HTTP 401", str(err))

    def test_reserve_never_repeated_once_sent(self):
        _, calls, _, err = self.run_wp("reserve", [net("read_timeout", True), OK])
        self.assertEqual(calls, 1)
        self.assertIn("20 min", str(err))

    def test_reserve_repeated_when_never_sent(self):
        out, calls, _, err = self.run_wp("reserve", [net("connect_timeout", False), OK])
        self.assertIsNone(err)
        self.assertEqual(calls, 2)

    def test_no_secret_in_messages(self):
        _, _, _, err = self.run_wp("status", [net("http", True, 403)])
        token = "YWJjZCBTRUNSRVQgZWZnaA"
        for leak in ("SECRET", "robot", token):
            self.assertNotIn(leak, str(err))

    def test_wrong_protocol(self):
        _, _, _, err = self.run_wp("status", [({"protocol": 5}, OK[1])])
        self.assertIn("V6 manquant", str(err))


class Quotas(unittest.TestCase):
    def test_budget_never_exceeds_grant(self):
        api = radar.Budget(dict(calls=3, deadline=time.time()+600))
        with patch.dict(os.environ, {"IGNAV_API_KEY": "k"}), patch.object(radar, "fetch", return_value={"ok": 1}) as f, \
                patch.object(radar.time, "sleep"):
            results = [api("one-way", {}) for _ in range(5)]
        self.assertEqual((f.call_count, api.remaining, results[3:]), (3, 0, [{}, {}]))

    def test_budget_stops_near_deadline(self):
        api = radar.Budget(dict(calls=10, deadline=time.time()+30))
        with patch.object(radar, "fetch") as f:
            self.assertEqual(api("one-way", {}), {})
        f.assert_not_called()

    def test_budget_stops_on_ignav_429(self):
        api = radar.Budget(dict(calls=10, deadline=time.time()+600))
        with patch.dict(os.environ, {"IGNAV_API_KEY": "k"}), patch.object(radar.time, "sleep"), \
                patch.object(radar, "fetch", side_effect=net("http", True, 429)):
            api("round-trip", {})
        self.assertEqual(api.remaining, 0)
        self.assertEqual(list(api.errors), ["round-trip HTTP 429"])

    def test_paid_mode_needs_confirmation(self):
        status = dict(live=False, ready=True, today=12, month=2939)
        with patch.dict(os.environ, {"IGNAV_API_KEY": "k"}, clear=True), \
                patch.object(radar, "wordpress", return_value=status) as wp, contextlib.redirect_stdout(io.StringIO()):
            with self.assertRaises(radar.Failure) as cm:
                radar.main("apercu")
        self.assertIn("APERCU", str(cm.exception))
        wp.assert_called_once_with("status", {})   # aucune réservation


    def test_diagnostic_is_free(self):
        urls = []
        def fake_fetch_json(url, *a, **kw):
            urls.append(url)
            body = OK[0] if url.endswith("/status") else {"live": False,"offers":[]}
            return body, dict(OK[1], ctype="application/json", server="hcdn")
        def fake_request_json(url, *a, **kw):
            urls.append(url)
            return {"ip": "203.0.113.9"}, OK[1]
        def fake_fetch(url, *a, **kw):
            urls.append(url)
            return dict(base="EUR", quote="MAD", rate=11.03, date=str(DAY))
        summary = io.StringIO()
        with patch.dict(os.environ, dict(ENV, GITHUB_STEP_SUMMARY=""), clear=True), \
                patch.object(radar, "fetch_json", fake_fetch_json), patch.object(radar, "request_json", fake_request_json), \
                patch.object(radar, "fetch", fake_fetch), contextlib.redirect_stdout(summary):
            radar.main("diagnostic")
        hosts = [urlsplit(u).hostname for u in urls]
        self.assertEqual(hosts, ["wp.example", "wp.example"])
        self.assertNotIn("ignav", " ".join(urls))
        self.assertIn("Connexion V6 réussie", summary.getvalue())


    def test_preview_offline_end_to_end(self):
        """Aperçu complet avec Ignav et WordPress simulés : 12 appels au plus, lot sans jeton."""
        calls = []
        def wp(endpoint, data):
            calls.append(endpoint)
            if endpoint == "status":
                return dict(protocol=6, live=False, ready=True, today=12, month=2939)
            if endpoint == "reserve":
                return dict(protocol=6, calls=12, deadline=time.time()+1200, token="jeton-unique",
                            serp=False, active=[], history={}, seq=1)
            self.assertEqual(data["token"], "jeton-unique")
            return dict(protocol=6, active=len(data["offers"]))
        api = Mock()
        api.remaining = 12
        with tempfile.TemporaryDirectory() as d, \
                patch.dict(os.environ, {"RSB_CONFIRM": "apercu", "IGNAV_API_KEY": "k", "RUNNER_TEMP": d}, clear=True), \
                patch.object(radar, "wordpress", wp), patch.object(radar, "get_fx", return_value=None), \
                patch.object(radar, "Budget", lambda grant: api), contextlib.redirect_stdout(io.StringIO()):
            radar.main("apercu")
            saved = Path(d, "rsb-v6-lot.json").read_text()
        self.assertEqual(calls, ["status", "reserve", "submit"])
        self.assertLessEqual(sum(api.stats.values()), 12)
        self.assertNotIn("jeton-unique", saved)
        self.assertGreater(json.loads(saved)["offers"],0)
        self.assertNotIn("https://",saved)


class Detection(unittest.TestCase):
    def test_observed_at_null_keeps_paid_result(self):
        def adjust(service, r):
            if service == "round-trip":
                r["observed_at"] = None
        v=prix.compare(Mock(adjust), PAIR, NOW)
        self.assertEqual(v["mad"],600)
        self.assertFalse(v["dated"])
        self.assertIsNone(prix.compare(Mock(adjust),PAIR,NOW,allow_undated=False))

    def test_rejections_are_counted(self):
        def adjust(service, r):
            if service == "round-trip":
                for it in r["itineraries"]:
                    it["price"]["status"] = "unverified"
        prix.REJETS.clear()
        self.assertIsNone(prix.compare(Mock(adjust), PAIR, NOW))
        self.assertEqual(prix.REJETS["recherche:prix_non_verifie"], 2)

    def test_vendor_name_whitespace_normalised(self):
        def adjust(service, r):
            if service == "booking-links":
                for g in r["booking_options"]:
                    for link in g["links"]:
                        link["provider_name"] = "  Royal   Air\tMaroc "
        self.assertEqual(prix.compare(Mock(adjust), PAIR, NOW)["groups"][0]["name"], "Royal Air Maroc")

    def test_vendor_name_rejected_like_wordpress(self):
        def adjust(service, r):
            if service == "booking-links":
                for g in r["booking_options"]:
                    for link in g["links"]:
                        link["provider_name"] = "Promo%20Vols"
        prix.REJETS.clear()
        self.assertIsNone(prix.compare(Mock(adjust), PAIR, NOW))
        self.assertTrue(prix.REJETS["lien:nom_vendeur"])
        self.assertTrue(prix.REJETS["achat:groupe_sans_lien_prix_verifie"])

    def test_scan_reports_rejections(self):
        with patch.dict(os.environ, {}, clear=True):
            batch = radar.scan(dict(seq=1, calls=38), {}, ("10.8", str(DAY)), Mock(), NOW)
        self.assertIn("rejets", batch["stats"])


PLUGIN = os.environ.get("RSB_PLUGIN_DIR", "")


@unittest.skipUnless(PLUGIN and Path(PLUGIN, "validation.php").is_file() and shutil.which("php"),
                     "RSB_PLUGIN_DIR ou php absent")
class ContratWordPress(unittest.TestCase):
    """Le lot produit par Python est passé tel quel à la validation PHP réelle."""
    def check(self, batch, now):
        with tempfile.TemporaryDirectory() as d:
            f = Path(d, "lot.json")
            f.write_text(json.dumps(batch))
            out = subprocess.run(["php", str(Path(__file__).with_name("php")/"contrat.php"),
                                  str(Path(PLUGIN, "validation.php")), str(f), str(now)],
                                 capture_output=True, text=True, timeout=30)
        self.assertEqual(out.returncode, 0, out.stderr)
        return json.loads(out.stdout)

    def test_scan_batch_accepted(self):
        with patch.dict(os.environ, {}, clear=True):
            batch = radar.scan(dict(seq=1, calls=38), {}, ("10.8", str(DAY)), Mock(), NOW)
        batch = json.loads(json.dumps(batch))
        res = self.check(batch, NOW)
        self.assertTrue(res["offers"])
        self.assertEqual(res["rejected"], [], res)
        self.assertTrue(res["batch_ok"], res)

    def test_bad_row_is_distinguished_in_validator(self):
        with patch.dict(os.environ, {}, clear=True):
            batch = radar.scan(dict(seq=1, calls=38), {}, ("10.8", str(DAY)), Mock(), NOW)
        batch = json.loads(json.dumps(batch))
        batch["offers"][0]["groups"][0]["name"] = "Air  Arabia"   # double espace
        res = self.check(batch, NOW)
        self.assertFalse(res["batch_ok"])
        self.assertEqual(len(res["rejected"]),1)
        self.assertGreater(len(res["offers"]),0)

    def test_old_observation_rejected_at_submit(self):
        with patch.dict(os.environ, {}, clear=True):
            batch = radar.scan(dict(seq=1, calls=38), {}, ("10.8", str(DAY)), Mock(), NOW)
        res = self.check(json.loads(json.dumps(batch)), NOW + 3100)
        self.assertFalse(res["batch_ok"])


if __name__ == "__main__":
    unittest.main()
