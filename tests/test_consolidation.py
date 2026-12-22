"""Tests 6.0.3. Aucune connexion à un service externe."""
import contextlib
import io
import json
import os
from pathlib import Path
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'rsb'))
from test_radar import Mock, NOW, PAIR, DAY
import prix
import radar
import reseau


def config(**opts):
    return dict(dict(protocol=6, live=False, ready=True, today=12, month=2939,
                     receipts=True, version="6.0.3"), **opts)


class Scenarios(unittest.TestCase):
    def setUp(self):
        self.stack=contextlib.ExitStack()
        self.addCleanup(self.stack.close)
        self.log=io.StringIO()
        self.stack.enter_context(contextlib.redirect_stdout(self.log))
        self.stack.enter_context(patch.dict(os.environ,dict(WP_USER="robot",WP_URL="https://wp.example",
                        WP_APP_PASSWORD="dummy",IGNAV_API_KEY="fake",RSB_CONFIRM="apercu",
                        RSB_REQUIRE_603="1"),clear=True))
        self.stack.enter_context(patch.object(reseau,"_sleep"))
        self.stack.enter_context(patch.object(radar.time,"sleep"))
        self.stack.enter_context(patch.object(reseau,"_resolve",side_effect=AssertionError("réseau interdit")))

    def test_diagnostic_cache_public_different(self):
        responses=[({"offers":[],"live":True},{"status":200,"elapsed":.01}),
                   (config(),{"status":200,"elapsed":.02,"ip":"127.0.0.1"})]
        with patch.object(radar,"fetch_json",side_effect=responses) as calls:
            with self.assertRaisesRegex(radar.Failure,"incohérent"):
                radar.main("diagnostic")
            self.assertEqual(calls.call_count,2)

    def test_mode_legacy_ne_declenche_pas_de_recherche(self):
        os.environ.pop("RSB_CONFIRM")
        os.environ["RSB_MODE"]="apercu"
        with patch.object(radar,"wordpress",return_value=config()) as call:
            with self.assertRaisesRegex(radar.Failure,"APERCU"):
                radar.main("apercu")
            call.assert_called_once_with("status",{})

    def test_connecteur_ancien_bloque_avant_reservation(self):
        with patch.object(radar,"wordpress",return_value=config(receipts=False)) as call:
            with self.assertRaisesRegex(radar.Failure,"6.0.3"):
                radar.main("apercu")
            call.assert_called_once_with("status",{})

    def test_quota_insuffisant_ou_lot_occupe(self):
        for values in [dict(today=1),dict(month=2),dict(busy=True),dict(ready=False)]:
            with patch.object(radar,"wordpress",return_value=config(**values)) as call:
                with self.assertRaises(radar.Failure):
                    radar.main("apercu")
                call.assert_called_once_with("status",{})

    def test_status_incomplet(self):
        with patch.object(radar,"fetch_json",return_value=({"protocol":6},{"status":200,"elapsed":0,"ip":"local"})):
            with self.assertRaisesRegex(radar.Failure,"incomplète"):
                radar.main("connexion")

    def test_deux_timeouts_puis_succes(self):
        timeout=reseau.NetError("connect_timeout",phase="connect",sent=False)
        response=(config(),{"status":200,"elapsed":0,"ip":"local"})
        with patch.object(reseau,"request_json",side_effect=[timeout,timeout,response]) as rr:
            radar.main("connexion")
            self.assertEqual(rr.call_count,3)
            self.assertTrue(all(x.args[0].endswith("/status") for x in rr.call_args_list))

    def check_receipt(self,match):
        calls=[]
        token='demo-token'
        def request(url,data,headers,**kw):
            calls.append(url.split("/")[-1])
            if url.endswith("/submit"):
                self.receipt=data["receipt"]
                raise reseau.NetError("read_timeout",phase="response",sent=True)
            ack=dict(receipt=self.receipt if match else "autre",confirmed=2,active=3)
            return config(ack=ack), {"status":200,"elapsed":0,"ip":"local"}
        with patch.object(reseau,"request_json",side_effect=request):
            if match:
                result=radar.submit_batch({},dict(token=token))
                self.assertEqual(result["confirmed"],2)
            else:
                with self.assertRaisesRegex(radar.Failure,"read_timeout"):
                    radar.submit_batch({},dict(token=token))
        self.assertEqual(calls,["submit","status"])
        self.assertNotIn(token,self.log.getvalue())

    def test_accuse_perdu_reconcilie(self):
        self.check_receipt(True)

    def test_mauvais_recu_pas_de_faux_succes(self):
        self.check_receipt(False)

    def test_zero_accepte_aucun_faux_succes(self):
        batch=dict(offers=[{}],checked=[PAIR],stats={})
        with self.assertRaisesRegex(radar.Failure,"Aucun tarif accepté"):
            radar.report_batch(batch,dict(confirmed=0,rejected=1,active=4),"apercu")

    def test_erreur_api_ne_retire_pas_l_ancienne_offre(self):
        grant=dict(calls=12,seq=1,deadline=time.time()+1100,active=[PAIR])
        api=radar.Budget(grant)
        with patch.object(radar,"fetch",side_effect=reseau.NetError("http",phase="http",status=429,sent=True)):
            result=radar.scan(grant,{},None,api,NOW)
        self.assertEqual(result["checked"],[])
        self.assertEqual(sum(api.stats.values()),1)

    def test_datation_sans_heure_privee_uniquement(self):
        def missing(service,resp):
            if service in ("round-trip","one-way"):
                resp["observed_at"]=None
        for mode in ("production","apercu"):
            api=Mock(missing)
            api.remaining=12
            batch=radar.scan(dict(calls=12,seq=1,mode=mode,dated_preview=True),{},None,api,NOW)
            if mode=="production":
                self.assertFalse(batch["offers"])
            else:
                self.assertTrue(batch["offers"])
                self.assertTrue(all(not f["dated"] and not f["deal"] for f in batch["offers"]))

    def test_repartition_deux_dates_dans_12_appels(self):
        api=Mock()
        grant=dict(calls=12,seq=1,mode="apercu",deadline=time.time()+1100)
        with patch.object(radar,"fetch",side_effect=lambda url,data,headers:api(url.split("/")[-1],data)):
            r=radar.scan(grant,{},("10.8",str(DAY)),radar.Budget(grant),NOW)
        self.assertLessEqual(len(api.log),12)
        self.assertGreaterEqual(len(r["checked"]),2)
        self.assertEqual(len({q["destination"] for op,q in api.log if op=="cheapest-dates"}),2)

    def test_historique_wordpress_prolonge_celui_du_depot(self):
        series={str(DAY.fromordinal(DAY.toordinal()-i)):[2000,1500,10] for i in range(1,8)}
        grant=dict(calls=12,seq=1,history={"CMN-IST":series},deadline=time.time()+600,token="fake",serp=False)
        seen={}
        def inspect(g,hist,*_):
            seen.update(hist["CMN-IST"])
            return dict(offers=[],checked=[],history={},stats={})
        with patch.object(radar,"wordpress",side_effect=[config(),grant,dict(active=0,confirmed=0,rejected=0,accepted_ids=[])]), \
             patch.object(radar,"scan",side_effect=inspect),patch.object(radar,"get_fx",return_value=None), \
             patch.object(radar,"submit_batch",return_value=dict(active=0,confirmed=0,rejected=0,accepted_ids=[])):
            with self.assertRaisesRegex(radar.Failure,"Aucun tarif"):
                radar.main("apercu")
        self.assertEqual({k:seen[k] for k in series},series)
        self.assertIn("2026-12-01",seen)

    def test_offre_ecartee_absente_du_resume(self):
        v=prix.compare(Mock(),PAIR,NOW)
        other=dict(v,d="MAD")
        with tempfile.TemporaryDirectory() as tmp:
            p=Path(tmp)/'report.md'
            os.environ['GITHUB_STEP_SUMMARY']=str(p)
            radar.report_batch(dict(offers=[v,other],stats={},checked=[PAIR]),
                               dict(confirmed=1,rejected=1,active=1,accepted_ids=["_".join(PAIR)]),"production")
            self.assertNotIn("→ MAD",p.read_text())
            self.assertIn("→ IST",p.read_text())
            self.assertNotIn("https://",p.read_text())

    def test_apercu_prive_meme_si_actions_est_public(self):
        v=prix.compare(Mock(),PAIR,NOW)
        with tempfile.TemporaryDirectory() as tmp:
            p=Path(tmp)/"report.md"
            os.environ["GITHUB_STEP_SUMMARY"]=str(p)
            radar.report_batch(dict(offers=[v],stats={},checked=[PAIR]),
                               dict(confirmed=1,rejected=0,active=1,accepted_ids=["_".join(PAIR)]),"apercu")
            text=p.read_text()+self.log.getvalue()
            self.assertIn("1 offre(s) datée(s)",text)
            for fragment in ["IST","CMN",PAIR[2],"https://","MAD"]:
                self.assertNotIn(fragment,text)

    def test_reservation_excessive_refusee_avant_ignav(self):
        grant=dict(calls=13,seq=1,deadline=time.time()+600,token="fake",serp=False)
        with patch.object(radar,"wordpress",side_effect=[config(today=160),grant]), \
             patch.object(radar,"get_fx",return_value=None),patch.object(radar,"scan") as scan:
            with self.assertRaisesRegex(radar.Failure,"Réservation incohérente"):
                radar.main("apercu")
            scan.assert_not_called()

    def test_recu_direct_non_concordant_refuse(self):
        with patch.object(radar,"wordpress",return_value={"receipt":"ancien"}) as call:
            with self.assertRaisesRegex(radar.Failure,"non concordant"):
                radar.submit_batch({},dict(token="fake"))
            self.assertEqual(call.call_count,1)

if __name__=="__main__":
    unittest.main()
