"""Scenari prudente / base / ottimo: le PHEV fanno km in elettrico diversi, quindi risparmio diverso.

Bug trovato il 28/12/2026 sul report Valsoia: con le fasce di km (sempre presenti) l'autonomia della
fascia si scalava sul rapporto scenario/base calcolato sul gruppo gia' cambiato, quindi rapporto 1 e
tre scenari identici."""
import sys, os
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from app.chat_analysis import run_chat_analysis

PROF = dict(n_phev=8, n_bev=0, km_giornalieri=110, profilo="Office", finestra_inizio="08:00", finestra_fine="17:00",
            pct_casa=0, p_rete_kw=60, autonomia_elettrica_km_phev=70)
an = run_chat_analysis(PROF)
sc = an["sedi"][0]["scenari"]
r = [sc[k]["risparmio_a_regime_eur"] for k in ("prudente", "base", "ottimo")]
q = [sc[k]["quota_elettrica_phev_pct"] for k in ("prudente", "base", "ottimo")]
assert r[0] < r[1] < r[2], r
assert q[0] < q[1] < q[2], q
assert sc["base"]["risparmio_a_regime_eur"] == an["sedi"][0]["economia"]["risparmio_a_regime_eur"]
print("scenari PHEV diversi:", r, q)
