"""Mix AC/DC scelto sul costo a 5 anni (dic. 2026).

Furgoni con piu' rientri e soste brevi: in 15 minuti una AC da 9 kW da' circa 2 kWh, una DC
molto di piu'. Il confronto deve scegliere la DC. Le auto aziendali che restano in sede tutto il
giorno restano a sole AC."""
import sys, os
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from app import chat_analysis as CA, schemas
from josa_core.chat_engine import profile_to_analysis_payload


def _furgoni():
    prof = dict(profilo="Last-mile", finestra_inizio="07:00", finestra_fine="21:00", n_veicoli=6, n_bev=6, n_phev=0,
                km_giornalieri=300, pct_casa=0, p_rete_kw=150, presenza_pct=100)
    pay = profile_to_analysis_payload(prof, None)
    p, econ = dict(pay["sedi"][0]), pay["economia"]
    g = dict(p["gruppi"][0], giri_per_veicolo_giorno=5, km_per_giro=60, tempo_disponibile_min=15, batteria_kwh=40)
    gr = [schemas.FleetGroup(**g)]
    cat = [schemas.HardwareSpec(**h) for h in p["catalogo_hardware"]]
    pol = schemas.EnginePolicy(**p["policy"])
    en = CA._energia(econ)
    ac = CA._nome_ac([h.model_dump() for h in cat])
    cfg, ver = CA._config_minima_verificata(gr, cat, pol, en, {ac: 6}, 60.0, 1e7)
    return CA._scegli_mix_ac_dc(gr, cat, pol, en, {ac: 6}, cfg, ver, 60.0, 1e7, p, econ, 0.10)


def test_furgoni_con_soste_brevi_scelgono_la_dc():
    cfg, _, mix = _furgoni()
    assert mix["vince"] == "con DC", mix["vince"]
    assert any("DC" in k for k in cfg)
    assert mix["differenza_dc_meno_ac_eur"] < 0
    # la soluzione con sole AC manda energia su strada, quella con DC molto meno
    assert mix["migliore_solo_ac"]["kwh_su_strada_anno"] > 2 * mix["migliore_con_dc"]["kwh_su_strada_anno"]


def test_giri_in_sequenza_e_ricarica_dall_arrivo():
    from app import engine
    prof = dict(profilo="Last-mile", finestra_inizio="07:00", finestra_fine="19:00", n_veicoli=3, n_bev=3, n_phev=0,
                km_giornalieri=450, pct_casa=0, p_rete_kw=150)
    pay = profile_to_analysis_payload(prof, None)
    p = pay["sedi"][0]
    g = dict(p["gruppi"][0], giri_per_veicolo_giorno=3, km_per_giro=150, tempo_disponibile_min=45)
    ev, vm, _, _ = engine._prepare_events([schemas.FleetGroup(**g)], schemas.EnginePolicy(**p["policy"]))
    usati = [vid for vid in vm if any(e["vid"] == vid and e["type"] == "drive" for e in ev)]
    assert usati
    for vid in usati:
        guide = sorted((e["s"], e["f"]) for e in ev if e["vid"] == vid and e["type"] == "drive")
        for (s0, f0), (s1, _) in zip(guide, guide[1:]):
            assert s1 >= f0 - 1e-9, (vid, guide)          # nessun giro sovrapposto
        for c in (e for e in ev if e["vid"] == vid and e["type"] == "charge" and e.get("kind") == "day"):
            assert any(abs(c["s"] - f) < 1e-6 or c["s"] >= f for _, f in guide)  # la ricarica parte all'arrivo
    assert all(vm[v].get("giri_oltre_finestra") for v in usati)  # 3 giri da 6 ore non stanno in 12 ore


if __name__ == "__main__":
    test_giri_in_sequenza_e_ricarica_dall_arrivo(); print("OK: giri in sequenza")
    test_furgoni_con_soste_brevi_scelgono_la_dc(); print("OK: furgoni scelgono la DC")
