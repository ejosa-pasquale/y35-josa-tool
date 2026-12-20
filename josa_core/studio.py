"""
Studio Y35 salvato e controllo "previsto vs reale".

1. Salva / riapri lo studio. Non c'è un database: lo studio diventa un file JSON che il
   cliente e il team conservano (come la base di partenza IPMVP). Il server ne estrae il
   piano (punti, energia, sessioni, picco, CO2 per sede), calcola l'impronta SHA-256 e la
   firma HMAC. Alla riapertura la firma dice se il file è quello emesso: il piano diventa
   il riferimento bloccato con cui confrontare i dati reali.

2. Previsto vs reale. Dopo mesi di esercizio si carica l'export sessioni delle colonnine
   (CPMS/OCPP o letture MID, stesso formato di /api/v1/carbon/sessions/import) e si
   confronta con il piano: energia per giorno lavorativo, sessioni per punto, picco di
   potenza, colonnine usate, energia annua e CO2 evitata. Serve a garantire lo studio
   (il dimensionamento ha tenuto?) e a dare una prima lettura della CO2; la misura
   verificabile della CO2 resta la pagina CO2 reale (/misura).

Il motore di dimensionamento non viene toccato: qui si leggono solo i suoi risultati.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import math
import os
import re
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from typing import Optional

FORMATO = "y35-studio"
VERSIONE = 1
GIORNI_LAVORATIVI_ANNO = 220      # stesso standard Y35 della chat (josa_core.chat_engine)
TOLLERANZA_DEFAULT_PCT = 15.0
MAX_FILE_BYTES = 8 * 1024 * 1024
SLOT_MIN = 15


# ── firma ───────────────────────────────────────────────────────────────────

def _normalizza(x):
    """Numeri interi scritti come 5.0 o 5 diventano uguali: il file passa dal browser
    e JavaScript non distingue 5 da 5.0. Senza questo la firma cambierebbe."""
    if isinstance(x, float):
        if math.isfinite(x) and x.is_integer():
            return int(x)
        return x
    if isinstance(x, dict):
        return {str(k): _normalizza(v) for k, v in x.items()}
    if isinstance(x, (list, tuple)):
        return [_normalizza(v) for v in x]
    return x


def _canonico(obj) -> str:
    return json.dumps(_normalizza(obj), sort_keys=True, ensure_ascii=False, separators=(",", ":"), allow_nan=False)


def _chiave() -> Optional[str]:
    """STUDIO_FIRMA_SECRET, altrimenti IPMVP_FIRMA_SECRET, altrimenti ACCESS_TOKEN_SECRET."""
    return (os.environ.get("STUDIO_FIRMA_SECRET") or os.environ.get("IPMVP_FIRMA_SECRET")
            or os.environ.get("ACCESS_TOKEN_SECRET") or None)


def _firma(digest: str) -> Optional[str]:
    k = _chiave()
    return hmac.new(k.encode(), digest.encode(), hashlib.sha256).hexdigest() if k else None


def _contenuto(f: dict) -> dict:
    return {k: f.get(k) for k in ("formato", "versione", "creato", "titolo", "riferimento", "piano", "dati")}


# ── piano dallo studio ──────────────────────────────────────────────────────

def _punti(config: dict) -> tuple[int, int]:
    ac = dc = 0
    for nome, q in (config or {}).items():
        q = int(q or 0)
        if re.search(r"\bDC\b", str(nome), re.I):
            dc += q
        else:
            ac += q
    return ac, dc


def _num(x, default=None):
    try:
        v = float(x)
        return v if math.isfinite(v) else default
    except (TypeError, ValueError):
        return default


def _piano_sede(nome: str, config: dict, kpi: dict, policy: dict, energia_giorno=None, picco_kw=None,
                n_veicoli=None) -> dict:
    ac, dc = _punti(config)
    sim_days = max(1.0, _num(kpi.get("sim_days"), 1.0))
    sessioni = _num(kpi.get("sessions_total"), 0.0) / sim_days
    energia = _num(energia_giorno)
    if energia is None:
        energia = _num(kpi.get("e_int"), 0.0) / sim_days
    veicoli = int(n_veicoli if n_veicoli is not None else _num(kpi.get("veh_total"), 0) or 0)
    co2 = _num(kpi.get("co2"))
    return {
        "nome": nome or "Sede",
        "punti_ac": ac,
        "punti_dc": dc,
        "configurazione": {k: int(v) for k, v in (config or {}).items() if int(v or 0) > 0},
        "veicoli": veicoli,
        "energia_sede_kwh_giorno": round(energia, 1),
        "energia_sede_kwh_anno": round(energia * GIORNI_LAVORATIVI_ANNO),
        "kwh_per_veicolo_giorno": round(energia / veicoli, 2) if veicoli else None,
        "sessioni_giorno": round(sessioni, 1),
        "sessioni_per_punto_giorno": round(sessioni / (ac + dc), 2) if ac + dc else None,
        "picco_kw": round(_num(picco_kw), 1) if _num(picco_kw) is not None else None,
        "potenza_disponibile_kw": _num((policy or {}).get("p_rete_kw")),
        "max_veicoli_per_punto_ac": _num((policy or {}).get("max_ac_veicoli_per_punto")),
        "max_veicoli_per_punto_dc": _num((policy or {}).get("max_dc_veicoli_per_punto")),
        "co2_evitata_t_anno": round(co2, 3) if co2 is not None else None,
    }


def piano_da_analisi(analisi: dict) -> dict:
    """Piano bloccato dai risultati dello studio. Accetta la risposta di /chat/analyze
    (con le sedi) oppure quella del percorso guidato ({soluzioni, policy, gruppi})."""
    if not isinstance(analisi, dict):
        raise ValueError("Studio senza risultati: fai prima l'analisi.")
    sedi = []
    if analisi.get("sedi"):
        for s in analisi["sedi"]:
            kpi = ((s.get("soluzioni") or [{}])[0] or {}).get("kpi") or {}
            policy = (s.get("payload_usato") or {}).get("policy") or {}
            config = s.get("configurazione_raccomandata") or s.get("configurazione_ottimizzatore") or {}
            sedi.append(_piano_sede(s.get("nome"), config, kpi, policy, s.get("energia_sede_kwh_giorno"),
                                    s.get("picco_kw"), int(s.get("n_phev") or 0) + int(s.get("n_bev") or 0)))
        fonte = "chat"
    elif analisi.get("soluzioni"):
        top = analisi["soluzioni"][0] or {}
        kpi = top.get("kpi") or {}
        n = sum(int(g.get("n_veicoli") or 0) for g in (analisi.get("gruppi") or [])) or None
        sedi.append(_piano_sede(analisi.get("nome") or "Sede", top.get("config") or {}, kpi,
                                analisi.get("policy") or {}, n_veicoli=n))
        fonte = "percorso guidato"
    else:
        raise ValueError("Studio senza soluzioni: fai prima l'analisi.")

    def somma(k):
        vals = [s[k] for s in sedi if s.get(k) is not None]
        return round(sum(vals), 3) if vals else None

    return {
        "fonte": fonte,
        "giorni_lavorativi_anno": GIORNI_LAVORATIVI_ANNO,
        "sedi": sedi,
        "totale": {
            "punti_ac": sum(s["punti_ac"] for s in sedi),
            "punti_dc": sum(s["punti_dc"] for s in sedi),
            "veicoli": sum(s["veicoli"] for s in sedi),
            "energia_sede_kwh_giorno": somma("energia_sede_kwh_giorno"),
            "energia_sede_kwh_anno": somma("energia_sede_kwh_anno"),
            "sessioni_giorno": somma("sessioni_giorno"),
            "co2_evitata_t_anno": somma("co2_evitata_t_anno"),
        },
    }


# ── salva / apri ─────────────────────────────────────────────────────────────

def salva(titolo: str, analisi: dict, dati: dict, ora: Optional[datetime] = None) -> dict:
    """File dello studio: piano estratto dal server + stato dell'interfaccia per riaprirlo."""
    piano = piano_da_analisi(analisi)
    ora = ora or datetime.now(timezone.utc)
    titolo = re.sub(r"[\x00-\x1f<>]", "", str(titolo or "").strip())[:120] or "Studio Y35"
    f = {"formato": FORMATO, "versione": VERSIONE, "creato": ora.replace(microsecond=0).isoformat(),
         "titolo": titolo, "riferimento": None, "piano": piano, "dati": dati or {}}
    f["riferimento"] = "Y35-ST-" + hashlib.sha256(_canonico({**f, "riferimento": None}).encode()).hexdigest()[:10].upper()
    digest = hashlib.sha256(_canonico(_contenuto(f)).encode()).hexdigest()
    firma = _firma(digest)
    f["impronta_sha256"] = digest
    f["firma_hmac_sha256"] = firma
    f["firmato"] = firma is not None
    return f


def leggi_file(testo: str) -> dict:
    if not isinstance(testo, str) or not testo.strip():
        raise ValueError("File dello studio mancante.")
    if len(testo.encode("utf-8")) > MAX_FILE_BYTES:
        raise ValueError("File dello studio troppo grande (massimo 8 MB).")
    try:
        f = json.loads(testo)
    except json.JSONDecodeError:
        raise ValueError("Il file non è uno studio Y35 (JSON non leggibile).")
    if not isinstance(f, dict) or f.get("formato") != FORMATO:
        raise ValueError("Il file non è uno studio Y35.")
    if int(f.get("versione") or 0) > VERSIONE:
        raise ValueError("Studio salvato con una versione più recente del tool.")
    return f


def verifica(f: dict) -> dict:
    """Controlla impronta e firma. Uno studio modificato si apre lo stesso, ma non vale
    come piano bloccato."""
    digest = hashlib.sha256(_canonico(_contenuto(f)).encode()).hexdigest()
    if digest != f.get("impronta_sha256"):
        stato, valido = "modificato", False
        motivo = "Il contenuto non corrisponde all'impronta: il file è stato modificato dopo il salvataggio."
    elif not f.get("firma_hmac_sha256"):
        stato, valido = "non_firmato", False
        motivo = "Studio salvato senza chiave di firma sul server: integro, ma non firmato."
    elif not _chiave():
        stato, valido = "non_verificabile", False
        motivo = "Il server non ha la chiave di firma: non posso confermare chi ha emesso lo studio."
    elif not hmac.compare_digest(_firma(digest) or "", f["firma_hmac_sha256"]):
        stato, valido = "firma_non_valida", False
        motivo = "Firma non valida: lo studio non è stato emesso da questo server."
    else:
        stato, valido, motivo = "valido", True, "Studio integro e firmato da Y35: il piano è bloccato."
    return {"valido": valido, "stato": stato, "motivo": motivo, "riferimento": f.get("riferimento"),
            "creato": f.get("creato"), "titolo": f.get("titolo")}


def apri(testo: str) -> dict:
    f = leggi_file(testo)
    return {**verifica(f), "piano": f.get("piano"), "dati": f.get("dati") or {}}


# ── previsto vs reale ───────────────────────────────────────────────────────

def _p95(valori: list[float]) -> Optional[float]:
    if not valori:
        return None
    v = sorted(valori)
    return v[min(len(v) - 1, max(0, math.ceil(0.95 * len(v)) - 1))]


def _sede_di(colonnina: str, nomi: list[str], mappa: dict) -> Optional[str]:
    if len(nomi) == 1:
        return nomi[0]
    c = (colonnina or "").strip()
    for sede, ids in (mappa or {}).items():
        if c and c in [str(i).strip() for i in ids or []]:
            return sede
    cl = c.lower()
    trovate = [n for n in nomi if n and n.lower() in cl]
    return max(trovate, key=len) if trovate else None


def _picchi_giornalieri(sessioni: list[dict]) -> dict:
    """Potenza media di ogni sessione (kWh / durata) distribuita sui quarti d'ora:
    picco del giorno = massima somma in un quarto d'ora. Solo sessioni con l'orario di fine."""
    slot = defaultdict(float)
    for s in sessioni:
        if not s.get("fine"):
            continue
        a = datetime.fromisoformat(s["inizio"]).replace(tzinfo=None)
        b = datetime.fromisoformat(s["fine"]).replace(tzinfo=None)
        ore = (b - a).total_seconds() / 3600.0
        if ore <= 0 or ore > 48:
            continue
        kw = s["kwh"] / ore
        t = a.replace(minute=(a.minute // SLOT_MIN) * SLOT_MIN, second=0, microsecond=0)
        while t < b:
            fine_slot = t + timedelta(minutes=SLOT_MIN)
            sovrap = (min(b, fine_slot) - max(a, t)).total_seconds() / (SLOT_MIN * 60)
            slot[t] += kw * sovrap
            t = fine_slot
    giorni = defaultdict(float)
    for t, kw in slot.items():
        giorni[t.date()] = max(giorni[t.date()], kw)
    return giorni


def _it(x: float, dec: int, segno: bool = False) -> str:
    """Numero all'italiana per i testi (virgola decimale, punto delle migliaia)."""
    t = f"{x:{'+' if segno else ''},.{dec}f}"
    return t.replace(",", "§").replace(".", ",").replace("§", ".")


def _scost(reale, previsto) -> Optional[float]:
    if reale is None or not previsto:
        return None
    return round((reale - previsto) / previsto * 100.0, 1)


def _stato(sc: Optional[float], tol: float) -> str:
    if sc is None:
        return "n/d"
    if abs(sc) <= tol:
        return "in linea"
    return "sopra" if sc > 0 else "sotto"


def _confronta_sede(p: dict, sess: list[dict], tol: float, n_veicoli_reali: Optional[int]) -> dict:
    feriali = [s for s in sess if s["data"].weekday() < 5]
    per_giorno_kwh = defaultdict(float)
    per_giorno_n = defaultdict(int)
    for s in feriali:
        per_giorno_kwh[s["data"]] += s["kwh"]
        per_giorno_n[s["data"]] += 1
    giorni = sorted(per_giorno_kwh)
    n_giorni = len(giorni)
    punti = p["punti_ac"] + p["punti_dc"]
    kwh_g = sum(per_giorno_kwh.values()) / n_giorni if n_giorni else None
    sess_g = sum(per_giorno_n.values()) / n_giorni if n_giorni else None
    sess_punto = [n / punti for n in per_giorno_n.values()] if punti else []
    colonnine = sorted({s["colonnina"] for s in sess if s["colonnina"]})
    badge = sorted({s["id_tag"] for s in sess if s["id_tag"]})
    veicoli = n_veicoli_reali or (len(badge) or None)
    picchi = _picchi_giornalieri(feriali)
    picco_max = round(max(picchi.values()), 1) if picchi else None

    if sess:
        d0, d1 = min(s["data"] for s in sess), max(s["data"] for s in sess)
        giorni_periodo = (d1 - d0).days + 1
        kwh_anno = sum(s["kwh"] for s in sess) * 365.0 / giorni_periodo
    else:
        d0 = d1 = None
        giorni_periodo = 0
        kwh_anno = None

    co2_reale = None
    if kwh_anno is not None and p.get("co2_evitata_t_anno") and p.get("energia_sede_kwh_anno"):
        co2_reale = round(p["co2_evitata_t_anno"] * kwh_anno / p["energia_sede_kwh_anno"], 3)

    kwh_veicolo = round(kwh_g / veicoli, 2) if (kwh_g is not None and veicoli) else None
    # limite di rotazione del piano: quello AC, o la media pesata sui punti se ci sono anche DC
    lim_ac, lim_dc = p.get("max_veicoli_per_punto_ac") or 0, p.get("max_veicoli_per_punto_dc") or 0
    rot_max = ((lim_ac * p["punti_ac"] + lim_dc * p["punti_dc"]) / punti) if (punti and lim_ac) else None
    sess_punto_p95 = round(_p95(sess_punto), 2) if sess_punto else None

    indicatori = []

    def ind(chiave, nome, unita, previsto, reale, nota=""):
        sc = _scost(reale, previsto)
        indicatori.append({"chiave": chiave, "nome": nome, "unita": unita, "previsto": previsto,
                           "reale": reale, "scostamento_pct": sc, "stato": _stato(sc, tol), "nota": nota})

    ind("energia_giorno", "Energia in sede per giorno lavorativo", "kWh", p["energia_sede_kwh_giorno"],
        round(kwh_g, 1) if kwh_g is not None else None, "media dei giorni feriali con almeno una ricarica")
    ind("energia_veicolo", "Energia per veicolo al giorno", "kWh", p.get("kwh_per_veicolo_giorno"), kwh_veicolo,
        "veicoli reali indicati" if n_veicoli_reali else ("badge diversi nell'export" if badge else "veicoli non noti"))
    ind("sessioni_giorno", "Sessioni per giorno lavorativo", "n", p["sessioni_giorno"],
        round(sess_g, 1) if sess_g is not None else None)
    ind("sessioni_punto", "Sessioni per punto al giorno", "n", p.get("sessioni_per_punto_giorno"),
        round(sess_g / punti, 2) if (sess_g is not None and punti) else None)
    ind("picco", "Picco di potenza (giorno peggiore)", "kW", p.get("picco_kw"), picco_max,
        "stimato da inizio, fine ed energia delle sessioni" if picchi else "l'export non ha l'orario di fine")
    ind("energia_anno", "Energia in sede in un anno", "kWh", p["energia_sede_kwh_anno"],
        round(kwh_anno) if kwh_anno is not None else None,
        f"riportata a 12 mesi da {giorni_periodo} giorni di dati" if giorni_periodo else "")
    ind("co2", "CO2 evitata (stima proporzionale)", "t/anno", p.get("co2_evitata_t_anno"), co2_reale,
        "in proporzione all'energia reale; la misura verificabile è nella pagina CO2 reale")

    # garanzia del dimensionamento: rotazione e potenza entro i limiti del piano
    controlli = []
    if rot_max and sess_punto_p95 is not None:
        ok = sess_punto_p95 <= rot_max
        controlli.append({"nome": "Rotazione sui punti", "ok": ok,
                          "dettaglio": f"{_it(sess_punto_p95, 2)} sessioni per punto nel 95% dei giorni (limite del piano {_it(rot_max, 1)})"})
    pdisp = p.get("potenza_disponibile_kw")
    if pdisp and picco_max is not None:
        ok = picco_max <= pdisp * 1.0
        controlli.append({"nome": "Potenza", "ok": ok,
                          "dettaglio": f"picco stimato {_it(picco_max, 1)} kW su {_it(pdisp, 0)} kW disponibili"})
    if colonnine and punti:
        controlli.append({"nome": "Punti installati usati", "ok": True,
                          "dettaglio": f"{len(colonnine)} colonnine nell'export su {punti} punti del piano"})
    sc_e = indicatori[0]["scostamento_pct"]
    if not n_giorni:
        esito = "dati_insufficienti"
        testo = "Nessuna ricarica nei giorni feriali per questa sede: controlla l'export o l'abbinamento delle colonnine."
    elif any(not c["ok"] for c in controlli):
        esito = "da_verificare"
        testo = "Il dimensionamento va rivisto: " + "; ".join(c["dettaglio"] for c in controlli if not c["ok"]) + "."
    elif sc_e is not None and sc_e > tol:
        esito = "domanda_superiore"
        testo = (f"Il dimensionamento ha tenuto, ma l'energia richiesta è {_it(sc_e, 1, True)}% rispetto al piano: "
                 "conviene ripetere lo studio con i dati reali prima di nuove auto.")
    else:
        esito = "tenuto"
        testo = "Il dimensionamento ha tenuto: rotazione e potenza sono entro i limiti del piano."
        if sc_e is not None and sc_e < -tol:
            testo += f" L'energia è {_it(sc_e, 1, True)}% rispetto al piano (meno auto elettriche o meno km del previsto)."

    return {"nome": p["nome"], "periodo_da": d0.isoformat() if d0 else None, "periodo_a": d1.isoformat() if d1 else None,
            "giorni_feriali_con_ricariche": n_giorni, "sessioni": len(sess), "colonnine_nell_export": len(colonnine),
            "badge_nell_export": len(badge), "indicatori": indicatori, "controlli": controlli,
            "esito": esito, "esito_testo": testo}


def previsto_vs_reale(testo_studio: str, csv_sessioni: str, tolleranza_pct: float = TOLLERANZA_DEFAULT_PCT,
                      n_veicoli_reali: Optional[dict] = None, colonnine_per_sede: Optional[dict] = None) -> dict:
    from josa_core.carbon.monitoring import leggi_sessioni_csv

    f = leggi_file(testo_studio)
    ver = verifica(f)
    piano = f.get("piano") or {}
    sedi_piano = piano.get("sedi") or []
    if not sedi_piano:
        raise ValueError("Lo studio non contiene il piano per sede.")
    if not isinstance(csv_sessioni, str) or not csv_sessioni.strip():
        raise ValueError("Export delle sessioni mancante.")
    if len(csv_sessioni.encode("utf-8")) > 20 * 1024 * 1024:
        raise ValueError("Export troppo grande (massimo 20 MB): dividilo per periodo.")
    tol = max(1.0, min(50.0, float(tolleranza_pct or TOLLERANZA_DEFAULT_PCT)))
    sessioni, scartate, _rows, col = leggi_sessioni_csv(csv_sessioni)
    if not sessioni:
        raise ValueError("Nessuna sessione valida nell'export.")

    nomi = [s["nome"] for s in sedi_piano]
    per_sede = defaultdict(list)
    senza_sede = defaultdict(float)
    for s in sessioni:
        sede = _sede_di(s["colonnina"], nomi, colonnine_per_sede or {})
        if sede is None:
            senza_sede[s["colonnina"] or "n/d"] += 1
        else:
            per_sede[sede].append(s)

    nv = n_veicoli_reali or {}
    risultati = [_confronta_sede(p, per_sede.get(p["nome"], []), tol,
                                 int(nv[p["nome"]]) if str(nv.get(p["nome"], "")).strip().isdigit() else None)
                 for p in sedi_piano]
    ordine = ["da_verificare", "domanda_superiore", "dati_insufficienti", "tenuto"]
    esito = min((r["esito"] for r in risultati), key=ordine.index)
    return {
        "studio": ver,
        "tolleranza_pct": tol,
        "sedi": risultati,
        "esito": esito,
        "sessioni_valide": len(sessioni),
        "sessioni_scartate": scartate[:50],
        "n_sessioni_scartate": len(scartate),
        "colonnine_senza_sede": dict(sorted(senza_sede.items())),
        "colonne_riconosciute": {k: _rows[0][i] for k, i in col.items()},
        "avvertenze": ([] if ver["valido"] else [ver["motivo"]]) + (
            ["Alcune colonnine non sono state abbinate a una sede: indica il nome della sede nell'ID colonnina "
             "o passa l'elenco colonnine per sede."] if senza_sede else []),
    }
