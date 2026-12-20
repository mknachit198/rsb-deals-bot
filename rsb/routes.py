"""Aéroports concrets, seuils indicatifs hérités de RSB. Extensible sans modifier le moteur."""
BASES = "CMN RAK RBA TNG AGA FEZ OUD NDR".split()
PRIORITES = """FEZ-JED CMN-IST AGA-IST TNG-IST CMN-JED CMN-ORY RAK-ORY CMN-MAD
CMN-BCN TNG-BCN RAK-STN CMN-DXB CMN-CAI CMN-TUN CMN-DOH RAK-BVA AGA-ORY
FEZ-BVA RBA-MAD NDR-CRL OUD-ORY RAK-LIS FEZ-BCN RBA-BVA AGA-BGY RAK-TSF""".split()
# Le code ville sert à retrouver le bon historique de la V5.
CONTEXTE = {}
for row in """
PAR ORY CDG BVA
LON STN LGW LHR LTN SEN
MIL BGY MXP LIN
VCE TSF
BRU CRL
IST SAW
ROM FCO CIA
NYC JFK EWR
YMQ YUL
YTO YYZ
DKR DSS
EAP BSL
TCI TFN TFS
STO ARN
RIO GIG
SAO GRU
""".strip().splitlines():
    codes = row.split()
    CONTEXTE.update(dict.fromkeys(codes, codes[0]))
AEROPORTS = {}
for row in """
700 Madrid MAD
700 Barcelone BCN
700 Séville SVQ
700 Lisbonne LIS
700 Porto OPO
700 Valence VLC
700 Malaga AGP
700 Alicante ALC
700 Bilbao BIO
700 Funchal FNC
700 Tenerife TFS TFN
700 Las_Palmas LPA
700 Gérone GRO
700 Murcie RMU
900 Paris ORY CDG BVA
900 Nice NCE
900 Bordeaux BOD
900 Montpellier MPL
900 Marseille MRS
900 Nantes NTE
900 Lille LIL
900 Toulouse TLS
900 Lyon LYS
900 Strasbourg SXB
900 Bruxelles BRU CRL
900 Milan MXP BGY LIN
900 Rome FCO CIA
900 Venise VCE TSF
900 Naples NAP
900 Turin TRN
900 Pise PSA
900 Bologne BLQ
900 Catane CTA
900 Vérone VRN
900 Amsterdam AMS
900 Eindhoven EIN
900 Rotterdam RTM
900 Berlin BER
900 Cologne CGN
900 Hambourg HAM
900 Karlsruhe FKB
900 Düsseldorf DUS NRN
900 Hanovre HAJ
900 Francfort FRA HHN
900 Nuremberg NUE
900 Munich MUC
900 Genève GVA
900 Zurich ZRH
900 Bâle BSL
900 Luxembourg LUX
1000 Istanbul IST SAW
1000 Antalya AYT
1200 Londres STN LGW LHR LTN SEN
1200 Dublin DUB
1200 Édimbourg EDI
1200 Manchester MAN
1200 Bristol BRS
1200 Birmingham BHX
1200 Vienne VIE
1200 Prague PRG
1200 Bratislava BTS
1200 Budapest BUD
1200 Malte MLA
1200 Varsovie WAW WMI
1200 Cracovie KRK
1200 Athènes ATH
1200 Bucarest OTP
1200 Copenhague CPH
1200 Stockholm ARN
1200 Oslo OSL
1200 Helsinki HEL
1200 Gdańsk GDN
1200 Sofia SOF
1500 Le_Caire CAI
1500 Tunis TUN
1500 Monastir MIR
1500 Hurghada HRG
1500 Charm_el-Cheikh SSH
2000 Djeddah JED
2000 Médine MED
2000 Riyad RUH
2500 Dubaï DXB
2500 Abou_Dhabi AUH
2500 Charjah SHJ
2500 Doha DOH
2500 Dakar DSS
2500 Abidjan ABJ
2500 Bamako BKO
2500 Conakry CKY
2500 Ouagadougou OUA
2500 Nouakchott NKC
0 New_York JFK EWR
0 Montréal YUL
0 Toronto YYZ
0 Miami MIA
0 Los_Angeles LAX
0 Bangkok BKK
0 Kuala_Lumpur KUL
0 Rio_de_Janeiro GIG
0 São_Paulo GRU
0 Le_Cap CPT
0 Johannesburg JNB
0 Malé MLE
0 Bali DPS
0 Pékin PEK PKX
0 Shanghai PVG
0 Tokyo NRT HND
0 Praia RAI
0 Sal SID
0 Tirana TIA
0 Amman AMM
0 Beyrouth BEY
0 Koweït KWI
0 Tbilissi TBS
""".strip().splitlines():
    cap, name, *airports = row.split()
    for airport in airports:
        AEROPORTS[airport] = (name.replace("_", " "), int(cap))

def route(o, d):
    return o + "-" + CONTEXTE.get(d, d)
