"""Cas synthétiques, sans réseau ni identifiants. Les URL .example ne vendent aucun billet."""
from datetime import datetime, timedelta, timezone
import contextlib
import copy
import io
import json
import os
from pathlib import Path
import sys
import time
import unittest
from unittest.mock import patch

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'rsb'))
import radar
from prix import compare, evaluate
from routes import route

NOW = int(time.time())
DAY = datetime.fromtimestamp(NOW, timezone.utc).date()
def dateplus(n):
    return (DAY+timedelta(days=n)).isoformat()

PAIR = ("CMN", "IST", dateplus(12), dateplus(19))

def stamp(ts):
    return datetime.fromtimestamp(ts, timezone.utc).isoformat().replace("+00:00","Z")

def fare(n,c):
    return {"amount":n, "currency":c, "status":"verified"}

def leg(a,b,d,code="AT"):
    return {"segments":[dict(marketing_carrier_code=code, flight_number="110",
        departure_airport=a, arrival_airport=b, departure_time_local=d+"T10:00:00",
        arrival_time_local=d+"T13:00:00", departure_time_utc=d+"T10:00:00Z", arrival_time_utc=d+"T13:00:00Z")]}

class Mock:
    def __init__(self, adjust=None):
        self.store={}
        self.adjust=adjust
        self.remaining=38
        self.log=[]
        self.stats=radar.Counter()
        self.errors=radar.Counter()
    def __call__(self,service,q):
        self.remaining-=1
        self.stats[service]+=1
        self.log.append((service,q))
        if service=="cheapest-dates":
            a=datetime.fromisoformat(q["departure_date_range"]["start"]).date()
            r={"dates":[dict(departure_date=str(a+timedelta(days=i)),return_date=str(a+timedelta(days=i+q["stay_days"])),
                          status="priced",price=dict(fare(500+i*10,"MAD"),status="unverified")) for i in range(31)]}
            if self.adjust:
                self.adjust(service,r)
            return r
        if service in ("round-trip","one-way"):
            a,b=q["origin"],q["destination"]
            fr=q["market"]=="FR"
            rows=[]
            for i in range(2):
                uid="mock"+str(len(self.store))
                n=(40 if fr else 600) if service=="round-trip" else 220
                code=(["AF","TO"] if fr else ["AT","TK"])[i]
                row=dict(ignav_id=uid,price=fare(n+10*i, "EUR" if fr else "MAD"),
                         outbound=leg(a,b,q["departure_date"],code))
                if service=="round-trip":
                    row["inbound"]=leg(b,a,q["return_date"],code)
                self.store[uid]=copy.deepcopy(row)
                rows.append(row)
            r=dict(itineraries=rows,observed_at=stamp(NOW-50))
        else:
            it=copy.deepcopy(self.store[q["ignav_id"]])
            n=it["price"]["amount"]
            legs=["outbound","inbound"] if "inbound" in it else ["outbound"]
            options=[]
            for k in legs:
                links=[dict(price=fare(n/len(legs)+fee, it["price"]["currency"]), provider_name="Même vendeur",
                      url="https://compagnie.example/"+k+"?a=1&b=2",specificity="exact_flight",provider_type="airline")
                      for fee in [5,0]]
                options.append(dict(legs=[k],links=links))
            r=dict(itinerary=it, booking_options=options)
        if self.adjust:
            self.adjust(service,r)
        return r

def only_booking(fn):
    def adjust(service,r):
        if service=="booking-links":
            fn(r)
    return compare(Mock(adjust),PAIR,NOW)

def history(vals):
    return {"CMN-IST":{dateplus(-i):[x,x-100,9] for i,x in enumerate(vals,1)}}

class Tests(unittest.TestCase):
    def test_purchases(self):
        v=compare(Mock(),PAIR,NOW)
        self.assertEqual(v["mad"],600)
        self.assertEqual(v["compared"],2)
        self.assertEqual([g["cents"] for g in v["groups"]],[30000,30000])
        self.assertNotEqual(v["groups"][0]["url"],v["groups"][1]["url"])
    def test_same_flight_combined(self):
        def change(r):
            g=r["booking_options"][0]
            g["legs"]=["outbound","inbound"]
            g["links"][0]["price"]=r["itinerary"]["price"]
            g["links"]=g["links"][:1]
            r["booking_options"]=[g]
        self.assertEqual(len(only_booking(change)["groups"]),1)
    def test_france(self):
        v=compare(Mock(),PAIR,NOW,("10.801",str(DAY)))
        self.assertEqual((v["mad"],v["market"],v["legs"]["inbound"][0]["flight"]),(433,"FR","AF 110"))
        self.assertEqual(v["compared"],4)
    def test_split(self):
        v=compare(Mock(),PAIR,NOW,split=True)
        self.assertEqual((v["mad"],v["groups"][1]["legs"]),(440,["inbound"]))
    def test_new_price_changes_winner(self):
        def change(r):
            if r["itinerary"]["price"]["amount"]==600:
                r["itinerary"]["price"]["amount"]=900
                for g in r["booking_options"]:
                    g["links"]=g["links"][:1]
                    g["links"][0]["price"]["amount"]=450
        v=only_booking(change)
        self.assertEqual((v["mad"],v["legs"]["outbound"][0]["flight"]),(610,"TK 110"))
    def test_no_return(self):
        self.assertIsNone(only_booking(lambda r:r["itinerary"].pop("inbound")))
    def test_missing_required_group(self):
        self.assertIsNone(only_booking(lambda r:r["booking_options"].pop()))
    def test_overlap(self):
        self.assertIsNone(only_booking(lambda r:r["booking_options"][1].update(legs=["outbound"])))
    def test_total_mismatch(self):
        self.assertIsNone(only_booking(lambda r:r["itinerary"]["price"].update(amount=599)))
    def test_currency(self):
        self.assertIsNone(only_booking(lambda r:r["itinerary"]["price"].update(currency="XYZ")))
    def test_unverified(self):
        self.assertIsNone(only_booking(lambda r:r["itinerary"]["price"].update(status="unverified")))
    def test_unpriced_link(self):
        self.assertIsNone(only_booking(lambda r:[l.pop("price") for l in r["booking_options"][0]["links"]]))
    def test_unsafe(self):
        for url in ["javascript:bad","http://example.org","https://foo@site.example","https://site.example\\other"]:
            self.assertIsNone(only_booking(lambda r:[l.update(url=url) for l in r["booking_options"][0]["links"]]))
    def test_swap_date(self):
        self.assertIsNone(only_booking(lambda r:r["itinerary"]["inbound"]["segments"][0].update(departure_time_local=dateplus(20)+"T10:00:00")))
    def test_switch_airport(self):
        self.assertIsNone(only_booking(lambda r:r["itinerary"]["outbound"]["segments"][0].update(arrival_airport="SAW")))
    def test_switch_flight(self):
        self.assertIsNone(only_booking(lambda r:r["itinerary"]["outbound"]["segments"][0].update(flight_number="555")))
    def test_stale(self):
        self.assertIsNone(compare(Mock(),PAIR,NOW+1800))
    def test_hist(self):
        h=history([2000]*7)
        h["CMN-IST"][str(DAY)]=[10,10,1]
        h["CMN-IST"][dateplus(-91)]=[20,10,1]
        self.assertTrue(evaluate(h,PAIR,1500,DAY)["record"])
        self.assertFalse(evaluate(h,PAIR,1650,DAY)["record"])
        self.assertFalse(evaluate(history([2000]*6),PAIR,1500,DAY)["record"])
        self.assertEqual(route("CMN","ORY"),"CMN-PAR")
    def test_31_dates(self):
        pool=radar.Signals(DAY,{})
        m=Mock()
        radar.calendar(m,pool,"CMN","IST",DAY+timedelta(days=4),7)
        self.assertEqual(len(pool.quotes),31)
        self.assertEqual(m.log[0][1]["departure_date_range"]["end"],dateplus(34))
        self.assertEqual(pool.updates()["CMN-IST"],[650,500,31])
    def test_different_returns(self):
        pool=radar.Signals(DAY,{})
        for d,mad in [(15,700),(19,600)]:
            pool.add("cache","CMN","IST",dateplus(12),dateplus(d),mad)
        self.assertEqual(len(pool.quotes),2)
        self.assertEqual(pool.ranked(),[("CMN","IST",dateplus(12),dateplus(19))])
    def test_error_counts(self):
        api=radar.Budget(dict(calls=1,deadline=time.time()+90))
        with patch.dict(os.environ,{"IGNAV_API_KEY":"mock"}),patch.object(radar,"fetch",side_effect=radar.Failure("HTTP 500")) as call:
            api("round-trip",{})
            api("round-trip",{})
            self.assertEqual(call.call_count,1)
            self.assertEqual(api.remaining,0)
    def test_no_fx_on_stale(self):
        with patch.object(radar,"fetch",return_value=dict(base="EUR",quote="MAD",date=dateplus(-6),rate=10.8)):
            self.assertIsNone(radar.get_fx(DAY))
    def test_connection_free(self):
        # Sortie capturée : sinon le journal GitHub affiche une fausse « Connexion V6 réussie ».
        with patch.object(radar,"wordpress",return_value=dict(live=False,today=0,month=0)) as post, patch.object(radar,"fetch") as get, \
                contextlib.redirect_stdout(io.StringIO()):
            radar.main("connexion")
            get.assert_not_called()
            post.assert_called_once_with("status",{})
    def test_no_paid_default(self):
        with patch.dict(os.environ,{},clear=True),patch.object(radar,"wordpress",return_value=dict(live=False,today=0,month=0)) as post:
            with self.assertRaises(radar.Failure), contextlib.redirect_stdout(io.StringIO()):
                radar.main("apercu")
            post.assert_called_once()
    def test_scan(self):
        with patch.dict(os.environ,{},clear=True):
            batch=radar.scan(dict(seq=1,calls=38),{},("10.8",str(DAY)),Mock(),NOW)
        self.assertTrue(batch["offers"])
        self.assertEqual(batch["stats"]["sources"]["calendrier"],31*6)
        self.assertTrue(batch["checked"])

if __name__=="__main__":
    unittest.main()
