"""6.1.0 : relevé large du cache, déclencheur et confirmation économe. Aucun réseau."""
import contextlib
import io
import os
from pathlib import Path
import sys
import time
import unittest
from unittest.mock import patch
from urllib import parse

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'rsb'))
from test_radar import Mock, NOW, DAY, dateplus
import prix
import radar
import reseau

FX=("10",str(DAY))

def past(low,n=20,key="FEZ-MAD"):
    return {key:{dateplus(-i):[low*2,low,20] for i in range(1,n+1)}}

def steady(service, r):
    """Calendrier au même prix que le vendeur simulé : 600 MAD."""
    if service=="cheapest-dates":
        for i,row in enumerate(r["dates"]):
            row["price"]["amount"]=600+i

def strict(calls=12, adjust=steady):
    """Vrai Budget : aucun appel au-delà de la réservation."""
    mock=Mock(adjust)
    grant=dict(calls=calls,seq=1,mode="production",deadline=time.time()+1100)
    def send(url,data,headers):
        return mock(url.split("/")[-1],data)
    return mock,grant,radar.Budget(grant),patch.object(radar,"fetch",side_effect=send)


class Detection(unittest.TestCase):
    def setUp(self):
        s=contextlib.ExitStack()
        self.addCleanup(s.close)
        s.enter_context(contextlib.redirect_stdout(io.StringIO()))
        s.enter_context(patch.dict(os.environ,{"IGNAV_API_KEY":"x","TP_TOKEN":"y"},clear=True))
        s.enter_context(patch.object(radar.time,"sleep"))
        s.enter_context(patch.object(reseau,"_resolve",side_effect=AssertionError("réseau interdit")))

    def test_declencheur(self):
        pair=("FEZ","MAD",dateplus(12),dateplus(19))
        base=prix.usual(past(1000),pair,DAY)
        self.assertEqual((base["reference"],base["low30"],base["days"]),(1000,1000,20))
        self.assertTrue(prix.anomaly(base,850))
        self.assertFalse(prix.anomaly(base,860))
        self.assertTrue(prix.anomaly(dict(base,low30=600),640))   # -36 %, même déjà vu à 600
        self.assertFalse(prix.anomaly(dict(base,low30=600),700))
        h=past(1000)
        h["FEZ-MAD"][dateplus(-3)]=[2000,600,20]
        self.assertFalse(prix.evaluate(h,pair,800,DAY)["deal"])     # déjà vu à 600
        self.assertTrue(prix.evaluate(h,pair,600,DAY)["deal"])
        self.assertFalse(prix.evaluate(past(1000,6),pair,300,DAY)["deal"])  # recul insuffisant

    def test_seuil_fixe_ne_suffit_plus(self):
        pair=("FEZ","MAD",dateplus(12),dateplus(19))
        self.assertFalse(prix.evaluate(past(500),pair,480,DAY)["deal"])

    def test_anomalie_passe_avant_les_autres(self):
        h={**past(2000,key="FEZ-IST"),**past(400,key="RAK-MAD"),**past(400,key="TNG-MAD")}
        pool=radar.Signals(DAY,h)
        pool.add("cache","RAK","MAD",dateplus(12),dateplus(19),390)
        pool.add("cache","TNG","MAD",dateplus(12),dateplus(19),900)
        pool.add("cache","FEZ","IST",dateplus(12),dateplus(19),1200)
        for seq in range(3):
            self.assertEqual([p[0] for p in pool.ranked(seq)],["FEZ","RAK"])  # 900 dépasse la limite
        self.assertEqual(pool.alerts,1)

    def test_trois_appels_par_offre_nouvelle(self):
        mock,grant,api,net=strict()
        pool=radar.Signals(DAY,past(1000))
        pool.add("cache","FEZ","MAD",dateplus(30),dateplus(37),450)
        with net:
            r=radar.scan(grant,pool.history,FX,api,NOW,pool)
        self.assertEqual([s for s,_ in mock.log],["cheapest-dates","round-trip","booking-links"])
        self.assertEqual(mock.log[0][1]["departure_date_range"]["start"],dateplus(15))
        self.assertEqual(mock.log[0][1]["stay_days"],7)
        v=r["offers"][0]
        self.assertEqual((v["out"],v["mad"],v["deal"],v["record"]),(dateplus(15),600,True,True))
        c=r["stats"]["confirmation"]
        self.assertEqual((c["liaison_lue"],c["liaison_retenue"],c["date_testee"],c["date_confirmee"]),(1,1,1,1))

    def test_un_seul_appel_si_la_liaison_est_devenue_chere(self):
        def dear(service,r):
            for row in r.get("dates",[]):
                row["price"]["amount"]=1500
        mock,grant,api,net=strict(adjust=dear)
        pool=radar.Signals(DAY,past(1000))
        pool.add("cache","FEZ","MAD",dateplus(30),dateplus(37),450)
        with net:
            r=radar.scan(grant,pool.history,FX,api,NOW,pool)
        self.assertEqual([s for s,_ in mock.log],["cheapest-dates"])
        self.assertEqual((r["offers"],r["checked"]),([],[]))

    def test_prix_disparu_non_publie_et_sans_appel_de_lien(self):
        def gone(service,r):                        # le vendeur demande bien plus que le calendrier
            for it in r.get("itineraries",[]):
                it["price"]["amount"]=1900
        mock,grant,api,net=strict(adjust=gone)
        pool=radar.Signals(DAY,past(1000))
        pool.add("cache","FEZ","MAD",dateplus(12),dateplus(19),300)
        with net:
            r=radar.scan(grant,pool.history,None,api,NOW,pool)
        self.assertEqual(r["offers"],[])
        self.assertEqual([s for s,_ in mock.log],["cheapest-dates","round-trip","round-trip"])
        self.assertEqual(len(r["checked"]),2)

    def test_france_seulement_si_le_maroc_depasse(self):
        mock,grant,api,net=strict(adjust=None)      # calendrier à 500, vendeur à 600
        pool=radar.Signals(DAY,past(1000))
        pool.add("cache","FEZ","MAD",dateplus(12),dateplus(19),420)
        with net:
            r=radar.scan(grant,pool.history,FX,api,NOW,pool)
        self.assertEqual([q["market"] for s,q in mock.log if s=="round-trip"],["MA","FR"])
        self.assertEqual((r["offers"][0]["market"],r["offers"][0]["mad"]),("FR",400))

    def test_prix_habituel_publie_sans_badge(self):
        mock,grant,api,net=strict()
        pool=radar.Signals(DAY,past(500))           # 600 : au-dessus de l'habitude, sous le seuil de 700
        pool.add("cache","FEZ","MAD",dateplus(12),dateplus(19),480)
        with net:
            r=radar.scan(grant,pool.history,FX,api,NOW,pool)
        self.assertEqual((r["offers"][0]["mad"],r["offers"][0]["deal"]),(600,False))

    def test_quota_respecte_et_liaisons_variees(self):
        h={}
        for o in radar.BASES:
            for d in ("MAD","BCN","LIS"):
                h.update(past(1000,key=o+"-"+d))
        for calls in (3,12,38):
            pool=radar.Signals(DAY,h)
            for key in h:
                for n in (12,14):
                    pool.add("cache",key[:3],key[4:],dateplus(n),dateplus(n+7),600)
            mock,grant,api,net=strict(calls)
            with net:
                r=radar.scan(grant,h,FX,api,NOW,pool)
            self.assertLessEqual(len(mock.log),calls)
            axes=[v["o"]+v["d"] for v in r["offers"]]
            self.assertEqual(len(axes),len(set(axes)))
            self.assertEqual(len(axes),calls//3)
            self.assertGreaterEqual(len({v["o"] for v in r["offers"]}),min(8,len(axes)))

    def test_offre_active_retiree_si_devenue_chere(self):
        mock,grant,api,net=strict()
        pair=("FEZ","TUN",dateplus(12),dateplus(19))
        def gone(service,r):
            steady(service,r)
            for it in r.get("itineraries",[]):
                if it["outbound"]["segments"][0]["arrival_airport"]=="TUN":
                    it["price"]["amount"]=1900
        mock,grant,api,net=strict(adjust=gone)
        pool=radar.Signals(DAY,past(1000,key="RAK-MAD"))
        pool.add("cache","RAK","MAD",dateplus(12),dateplus(19),600)
        pool.add("cache","FEZ","TUN",dateplus(12),dateplus(19),300)
        grant.update(active=[list(pair)],prices={"_".join(pair):450})
        with net:
            r=radar.scan(grant,pool.history,None,api,NOW,pool)
        self.assertIn(pair,r["checked"])
        self.assertEqual([v["o"] for v in r["offers"]],["RAK"])
        self.assertEqual([q["origin"] for s,q in mock.log if s=="cheapest-dates"],["RAK"])  # FEZ-TUN déjà suivi

    def test_releve_large(self):
        seen=[]
        def answer(url,data=None,headers=None,timeout=42):
            q=dict(parse.parse_qsl(url.split("?")[1]))
            seen.append(q)
            month=q["departure_at"]
            if q["one_way"]=="false":
                if q["origin"]!="FEZ":
                    return dict(success=True,data=[])
                return dict(success=True,currency="eur",data=[
                    dict(origin_airport="FEZ",destination_airport="MAD",price=30+i,transfers=0,return_transfers=0,
                         departure_at=dateplus(20+i)+"T08:00:00",return_at=dateplus(27+i)+"T08:00:00") for i in range(3)]
                    +[dict(origin_airport="FEZ",destination_airport="MAD",price=1,transfers=2,
                           departure_at=dateplus(20)+"T08:00:00",return_at=dateplus(27)+"T08:00:00"),{"price":"faux"}])
            shift=30 if q["origin"]=="FEZ" else 35
            origin,dest=("FEZ","MAD") if q["origin"]=="FEZ" else ("MAD","FEZ")
            return dict(success=True,data=[dict(origin_airport=origin,destination_airport=dest,price=10,
                                                departure_at=dateplus(shift)+"T08:00:00")])
        with patch.object(radar,"fetch",side_effect=answer):
            pool=radar.gather(DAY,past(1000),FX)
        self.assertEqual(len(seen),8*6+6)
        self.assertEqual(pool.quotes[("FEZ","MAD",dateplus(30),dateplus(35))],(200,"combine"))
        self.assertEqual(pool.updates()["FEZ-MAD"],[305,200,4])
        self.assertTrue(all("token" not in q for q in seen))

    def test_cache_en_panne_puis_secours(self):
        with patch.object(radar,"fetch",side_effect=reseau.NetError("http",phase="http",status=500,sent=True)) as f:
            pool=radar.gather(DAY,past(1000),FX)
        self.assertLessEqual(f.call_count,radar.Radar.ERRORS+6)
        self.assertFalse(pool.quotes)
        mock,grant,api,net=strict()
        with net:
            r=radar.scan(grant,{},FX,api,NOW,pool)
        self.assertEqual(sum(s=="cheapest-dates" for s,_ in mock.log),2)
        self.assertLessEqual(len(mock.log),12)
        self.assertTrue(r["checked"])

    def planifie(self, age=None, event="schedule", **opts):
        """Vrai main() : renvoie les points WordPress contactés."""
        status=dict(protocol=6,live=True,ready=True,today=160,month=2000,receipts=True,wide_history=True)
        status.update(opts)
        offers=[] if age is None else [dict(observed=int(time.time()-age))]
        env=dict(GITHUB_EVENT_NAME=event,RSB_CONFIRM="production",WP_URL="https://wp.example",RSB_REQUIRE_603="1")
        with patch.dict(os.environ,env), \
             patch.object(radar,"fetch_json",return_value=({"offers":offers},{})), \
             patch.object(radar,"get_fx",return_value=None), \
             patch.object(radar,"wordpress",side_effect=[status,radar.Failure("réservation demandée")]) as wp:
            try:
                radar.main("production")
            except radar.Failure as e:
                self.assertIn("réservation demandée",str(e))
        return [c.args[0] for c in wp.call_args_list]

    def test_passage_planifie_trop_proche_gratuit(self):
        self.assertEqual(self.planifie(3600),["status"])
        self.assertEqual(self.planifie(5*3600),["status"])
        self.assertEqual(self.planifie(6*3600),["status","reserve"])
        self.assertEqual(self.planifie(None),["status","reserve"])

    def test_passage_planifie_quota_ou_lot(self):
        self.assertEqual(self.planifie(None,today=2),["status"])
        self.assertEqual(self.planifie(None,busy=True),["status"])

    def test_lancement_manuel_non_bloque(self):
        self.assertEqual(self.planifie(60,event="workflow_dispatch"),["status","reserve"])

if __name__=="__main__":
    unittest.main()
