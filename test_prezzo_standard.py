"""Prezzo standard dell'energia aggiornato ogni 3 mesi dal PUN medio di 12 mesi."""
import json
from datetime import date
from josa_core import prezzo_standard as ps

dati = json.loads(ps.FILE_PUN.read_text(encoding="utf-8"))
s = ps.stato(date(2026, 12, 26), dati)
assert s["azienda_eur_kwh"] == 0.26 and s["casa_eur_kwh"] == 0.26 and s["mesi"] == ["2025-12", "2026-11"]
assert abs(s["pun_medio_eur_kwh"] - 0.1585) < 1e-4 and s["prossimo_aggiornamento"] == "2027-01-01"
assert s["azienda_ultimo_mese_eur_kwh"] == 0.358
# 1 gennaio 2027 senza il PUN di dicembre: resta il valore precedente, con avviso per il team
s = ps.stato(date(2027, 1, 5), dati)
assert s["azienda_eur_kwh"] == 0.26 and s["aggiornamento_in_ritardo"]["mesi_mancanti"] == ["2026-12"]
# con il PUN di dicembre (es. 250 EUR/MWh) il valore si aggiorna da solo: 12 mesi gen-dic 2026
d2 = dict(dati, eur_mwh=dict(dati["eur_mwh"], **{"2026-12": 250.0}))
s = ps.stato(date(2027, 1, 5), d2)
pun = (sum(v for k, v in d2["eur_mwh"].items() if k.startswith("2026")) / 12)
assert s["mesi"] == ["2026-01", "2026-12"] and s["aggiornamento_in_ritardo"] is None
assert s["azienda_eur_kwh"] == round(pun / 1000 * 1.10 + 0.0845, 2) and s["prossimo_aggiornamento"] == "2027-04-01"
# prima della data di aggiornamento il valore non cambia anche se i dati ci sono
assert ps.stato(date(2026, 12, 31), d2)["azienda_eur_kwh"] == 0.26
print("OK: prezzo standard trimestrale", s["azienda_eur_kwh"])
