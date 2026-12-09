"""Segnali pubblici di un'azienda, raccolti da Claude con la ricerca web.

Per ogni azienda Claude cerca sul web (Piano Spostamenti Casa-Lavoro, bilancio di
sostenibilita', notizie, annunci di lavoro) e compila una scheda con i segnali
che fanno pensare a un passaggio all'elettrico, ognuno con la sua fonte. Il
punteggio lo calcola punteggio.py, non il modello.

Due modi:
  scheda_azienda(nome)            un'azienda che il team conosce gia'
  trova_aziende(regione, settore) aziende nuove con segnali recenti nella regione

Richiede ANTHROPIC_API_KEY. Modello: LEAD_MODELLO (predefinito claude-opus-5-5).
"""
from __future__ import annotations

import datetime as _dt
import json
import logging
import os
import re
import threading
import time
from typing import Callable, Optional

log = logging.getLogger(__name__)

MODELLO = os.environ.get("LEAD_MODELLO", "claude-opus-5-5")
EFFORT = os.environ.get("LEAD_EFFORT", "medium")
MAX_RICERCHE = 6
MAX_LETTURE = 5
MAX_CONTINUAZIONI = 6
CACHE_TTL_S = 7 * 24 * 3600

TIPI_SEGNALE = ["piano_flotta_con_date", "colonnine_previste", "car_policy_recente", "nuova_sede",
                "annuncio_lavoro_flotta", "target_emissioni", "flotta_gia_elettrica", "altro"]

STRUMENTI_WEB = [
    {"type": "web_search_20260318", "name": "web_search", "max_uses": MAX_RICERCHE,
     "user_location": {"type": "approximate", "country": "IT"}},
    {"type": "web_fetch_20260318", "name": "web_fetch", "max_uses": MAX_LETTURE,
     "max_content_tokens": 40000},
]

_NULL_STR = {"type": ["string", "null"]}
_NULL_INT = {"type": ["integer", "null"]}

STRUMENTO_SCHEDA = {
    "name": "salva_scheda",
    "description": "Salva la scheda dell'azienda con i segnali trovati. Chiamalo una sola volta, alla fine della ricerca.",
    "input_schema": {
        "type": "object", "additionalProperties": False,
        "required": ["trovata", "ragione_sociale", "sito_web", "comune_sede", "regione", "settore",
                     "dipendenti", "auto_aziendali", "quota_elettrica_pct", "sedi", "segnali",
                     "cosa_manca", "aggancio"],
        "properties": {
            "trovata": {"type": "boolean"},
            "ragione_sociale": _NULL_STR,
            "sito_web": {"type": ["string", "null"], "description": "Dominio del sito aziendale, es. retex.it"},
            "comune_sede": _NULL_STR,
            "regione": {"type": ["string", "null"], "description": "Regione italiana della sede principale"},
            "settore": _NULL_STR,
            "dipendenti": _NULL_INT,
            "auto_aziendali": {"type": ["integer", "null"], "description": "Auto aziendali (flotta), solo se pubblicato"},
            "quota_elettrica_pct": {"type": ["number", "null"], "description": "% di auto elettriche pure, solo se pubblicata"},
            "sedi": {"type": "array", "items": {"type": "string"}, "description": "Comuni delle sedi italiane principali"},
            "segnali": {"type": "array", "items": {
                "type": "object", "additionalProperties": False,
                "required": ["tipo", "descrizione", "data", "fonte_url"],
                "properties": {
                    "tipo": {"type": "string", "enum": TIPI_SEGNALE},
                    "descrizione": {"type": "string", "description": "Un fatto con numeri e date, max 200 caratteri"},
                    "data": {"type": ["string", "null"], "description": "Data o anno del documento"},
                    "fonte_url": {"type": "string"},
                }}},
            "cosa_manca": {"type": "string", "description": "Dati importanti non trovati, una riga"},
            "aggancio": {"type": "string", "description": "Argomento concreto per il primo contatto di Y35, una riga"},
        },
    },
}

STRUMENTO_CANDIDATE = {
    "name": "salva_candidate",
    "description": "Salva l'elenco delle aziende trovate. Chiamalo una sola volta, alla fine.",
    "input_schema": {
        "type": "object", "additionalProperties": False, "required": ["aziende"],
        "properties": {"aziende": {"type": "array", "items": {
            "type": "object", "additionalProperties": False,
            "required": ["nome", "comune", "motivo", "fonte_url"],
            "properties": {"nome": {"type": "string"}, "comune": _NULL_STR,
                           "motivo": {"type": "string"}, "fonte_url": {"type": "string"}}}}},
    },
}

SISTEMA = """Lavori per Y35, che dimensiona la ricarica dei veicoli elettrici nelle sedi aziendali (quanti punti AC e DC, che potenza, quanto costa). Prepari schede di aziende italiane per capire chi sta per elettrificare la flotta aziendale e perché proprio ora.

Dove cercare, in quest'ordine:
1. Piano Spostamenti Casa-Lavoro (PSCL) dell'azienda: è pubblico, annuale, e spesso riporta numero di auto aziendali, alimentazione, colonnine esistenti e previste, car policy. Cerca "<azienda> piano spostamenti casa lavoro" e i PDF sul sito aziendale.
2. Bilancio di sostenibilità, DNF o report CSRD: flotta, target Scope 1 con date, policy auto.
3. Notizie degli ultimi 24 mesi: colonnine inaugurate o previste, nuova car policy, nuove sedi, ampliamenti, fotovoltaico.
4. Annunci di lavoro per fleet manager, mobility manager, energy manager.

Regole:
- Riporta solo fatti che leggi in una fonte, con il suo indirizzo esatto. Se un dato non c'è, metti null. Non stimare numeri di auto o dipendenti.
- Un segnale = un fatto verificabile con numeri e date. Preferisci documenti recenti; segnala l'anno.
- Se la flotta è già in gran parte elettrica, usa il tipo flotta_gia_elettrica.
- Se trovi aziende omonime, scegli quella italiana più vicina al comune indicato e dillo in cosa_manca.
- Scrivi in italiano semplice. Alla fine chiama salva_scheda una sola volta."""

SISTEMA_SCOPERTA = """Lavori per Y35, che dimensiona la ricarica dei veicoli elettrici nelle sedi aziendali. Cerchi aziende italiane che con buona probabilità installeranno colonnine o elettrificheranno la flotta nei prossimi 12 mesi.

Fonti migliori: Piani Spostamenti Casa-Lavoro (PSCL) pubblicati come PDF, che riportano auto aziendali, colonnine previste e car policy; politiche di decarbonizzazione con date; notizie recenti su colonnine aziendali previste o nuove car policy.
Escludi: pubbliche amministrazioni, università, ospedali, aziende sanitarie, utility e operatori di ricarica, produttori di colonnine, società di noleggio, e le aziende nell'elenco da escludere.
Preferisci aziende con 50-500 auto aziendali o 100-3000 dipendenti e sedi nella regione richiesta.
Riporta solo aziende che hai trovato in una fonte, con l'indirizzo esatto. Alla fine chiama salva_candidate una sola volta."""

_cache: dict = {}
_cache_lock = threading.Lock()
_client = None


def disponibile() -> bool:
    return bool(os.environ.get("ANTHROPIC_API_KEY", "").strip())


def _cliente():
    global _client
    if _client is None:
        import anthropic
        _client = anthropic.Anthropic(timeout=600.0, max_retries=2)
    return _client


def _chiave(*parti) -> str:
    return "|".join(re.sub(r"\s+", " ", str(p or "")).strip().lower() for p in parti)


def _oggi() -> str:
    return _dt.date.today().isoformat()


def _esegui(sistema: str, richiesta: str, strumento: dict) -> Optional[dict]:
    """Conversazione con ricerca web finche' Claude chiama lo strumento finale.
    Restituisce l'input dello strumento, o None."""
    messaggi = [{"role": "user", "content": richiesta}]
    contenitore = None
    for _ in range(MAX_CONTINUAZIONI):
        parametri = dict(
            model=MODELLO,
            max_tokens=16000,
            output_config={"effort": EFFORT},
            system=sistema,
            tools=STRUMENTI_WEB + [strumento],
            messages=messaggi,
        )
        if contenitore:
            # La ricerca web con filtro dinamico usa un contenitore: va ripassato
            # nelle continuazioni, altrimenti la richiesta viene rifiutata.
            parametri["container"] = contenitore
        risposta = _cliente().messages.create(**parametri)
        contenitore = getattr(getattr(risposta, "container", None), "id", None) or contenitore
        for blocco in risposta.content:
            if blocco.type == "tool_use" and blocco.name == strumento["name"]:
                dati = blocco.input
                if isinstance(dati, str):
                    try:
                        dati = json.loads(dati)
                    except json.JSONDecodeError:
                        return None
                return dati if isinstance(dati, dict) else None
        if risposta.stop_reason == "pause_turn":
            messaggi.append({"role": "assistant", "content": risposta.content})
            continue
        if risposta.stop_reason == "refusal":
            log.warning("[LEAD] richiesta rifiutata: %s", getattr(risposta, "stop_details", None))
            return None
        # Ha finito senza chiamare lo strumento: glielo chiediamo una volta.
        messaggi.append({"role": "assistant", "content": risposta.content})
        messaggi.append({"role": "user", "content": f"Ora chiama {strumento['name']} con quello che hai trovato."})
    return None


def descrivi_errore(e: Exception) -> str:
    """Messaggio leggibile per il team, con il motivo dato dall'API (senza dati sensibili)."""
    motivo = ""
    corpo = getattr(e, "body", None)
    if isinstance(corpo, dict):
        err = corpo.get("error") if isinstance(corpo.get("error"), dict) else corpo
        motivo = str(err.get("message") or "")
    if not motivo:
        motivo = str(getattr(e, "message", "") or e)
    motivo = re.sub(r"sk-ant-[A-Za-z0-9_\-]+", "***", motivo)
    stato = getattr(e, "status_code", None)
    testa = f"{type(e).__name__}" + (f" {stato}" if stato else "")
    return f"Ricerca non riuscita ({testa}): {_testo(motivo, 300)}" if motivo else f"Ricerca non riuscita ({testa})"


def _testo(v, n: int) -> str:
    return re.sub(r"\s+", " ", str(v or "")).strip()[:n]


def _intero(v) -> Optional[int]:
    try:
        n = int(v)
        return n if 0 < n < 10_000_000 else None
    except (TypeError, ValueError):
        return None


def normalizza_scheda(d: Optional[dict], nome: str) -> dict:
    d = d or {}
    segnali = []
    for s in (d.get("segnali") or [])[:10]:
        if not isinstance(s, dict):
            continue
        url = _testo(s.get("fonte_url"), 400)
        tipo = s.get("tipo") if s.get("tipo") in TIPI_SEGNALE else "altro"
        if not url.startswith("http") or not s.get("descrizione"):
            continue
        segnali.append({"tipo": tipo, "descrizione": _testo(s.get("descrizione"), 300),
                        "data": _testo(s.get("data"), 40) or None, "fonte_url": url})
    quota = d.get("quota_elettrica_pct")
    try:
        quota = float(quota) if quota is not None else None
        quota = quota if quota is not None and 0 <= quota <= 100 else None
    except (TypeError, ValueError):
        quota = None
    from .eventi import normalizza_dominio
    return {
        "nome_cercato": _testo(nome, 160),
        "trovata": bool(d.get("trovata")),
        "ragione_sociale": _testo(d.get("ragione_sociale"), 160) or _testo(nome, 160),
        "sito_web": normalizza_dominio(d.get("sito_web") or ""),
        "comune_sede": _testo(d.get("comune_sede"), 80),
        "regione": _testo(d.get("regione"), 40),
        "settore": _testo(d.get("settore"), 120),
        "dipendenti": _intero(d.get("dipendenti")),
        "auto_aziendali": _intero(d.get("auto_aziendali")),
        "quota_elettrica_pct": quota,
        "sedi": [_testo(s, 80) for s in (d.get("sedi") or [])[:10] if s],
        "segnali": segnali,
        "cosa_manca": _testo(d.get("cosa_manca"), 300),
        "aggancio": _testo(d.get("aggancio"), 300),
    }


def scheda_azienda(nome: str, comune: str = "", usa_cache: bool = True) -> dict:
    """Scheda di un'azienda con i segnali pubblici. Non solleva eccezioni:
    in caso di errore restituisce una scheda con trovata=False ed errore."""
    chiave = _chiave("scheda", nome, comune)
    if usa_cache:
        with _cache_lock:
            hit = _cache.get(chiave)
        if hit and time.time() - hit[0] < CACHE_TTL_S:
            return hit[1]
    richiesta = (f"Data di oggi: {_oggi()}.\nAzienda: {nome}" + (f"\nComune o zona: {comune}" if comune else "") +
                 "\nPrepara la scheda.")
    try:
        dati = _esegui(SISTEMA, richiesta, STRUMENTO_SCHEDA)
    except Exception as e:  # rete, chiave, limiti
        log.exception("[LEAD] ricerca fallita per %s", nome)
        scheda = normalizza_scheda(None, nome)
        scheda["errore"] = descrivi_errore(e)
        return scheda
    scheda = normalizza_scheda(dati, nome)
    if dati is None:
        scheda["errore"] = "Nessuna scheda restituita"
    else:
        with _cache_lock:
            _cache[chiave] = (time.time(), scheda)
    return scheda


def trova_aziende(regione: str, settore: str = "", quante: int = 8, escludi: Optional[list[str]] = None) -> list[dict]:
    """Aziende nuove con segnali recenti nella regione. Solleva RuntimeError se la ricerca fallisce."""
    quante = max(1, min(int(quante or 8), 15))
    escludi = [e for e in (escludi or []) if e][:50]
    richiesta = (f"Data di oggi: {_oggi()}.\nRegione: {regione}\n" +
                 (f"Settore: {settore}\n" if settore else "") +
                 f"Trova fino a {quante} aziende.\n" +
                 (f"Da escludere (già clienti o già in elenco): {', '.join(escludi)}\n" if escludi else ""))
    dati = _esegui(SISTEMA_SCOPERTA, richiesta, STRUMENTO_CANDIDATE)
    if dati is None:
        raise RuntimeError("Nessun elenco restituito")
    visti, aziende = {_chiave(e) for e in escludi}, []
    for a in dati.get("aziende") or []:
        nome = _testo(a.get("nome"), 160)
        if not nome or _chiave(nome) in visti:
            continue
        visti.add(_chiave(nome))
        aziende.append({"nome": nome, "comune": _testo(a.get("comune"), 80),
                        "motivo": _testo(a.get("motivo"), 300), "fonte_url": _testo(a.get("fonte_url"), 400)})
    return aziende[:quante]


# ── Ricerche in corso (in memoria) ──────────────────────────────────────────

_ricerche: dict = {}
_ricerche_lock = threading.Lock()
MAX_RICERCHE_IN_MEMORIA = 50


def avvia(funzione: Callable[[dict], None]) -> str:
    """Avvia una ricerca in un thread e restituisce l'id da interrogare."""
    import secrets
    rid = secrets.token_hex(8)
    stato = {"id": rid, "stato": "in_corso", "avviata": time.time(), "fase": "Avvio", "righe": [],
             "candidate": None, "errore": None}
    with _ricerche_lock:
        if len(_ricerche) >= MAX_RICERCHE_IN_MEMORIA:
            for vecchia in sorted(_ricerche, key=lambda k: _ricerche[k]["avviata"])[:10]:
                _ricerche.pop(vecchia, None)
        _ricerche[rid] = stato

    def corri():
        try:
            funzione(stato)
            stato["stato"] = "completata"
        except Exception as e:
            log.exception("[LEAD] ricerca %s fallita", rid)
            stato["stato"], stato["errore"] = "errore", descrivi_errore(e)
        stato["fase"] = "Fatto"

    threading.Thread(target=corri, daemon=True).start()
    return rid


def stato_ricerca(rid: str) -> Optional[dict]:
    with _ricerche_lock:
        s = _ricerche.get(rid)
        return json.loads(json.dumps(s)) if s else None
