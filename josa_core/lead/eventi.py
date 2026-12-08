"""Segnali dal tool: quali funzioni usano le aziende.

Si registra solo il DOMINIO dell'email aziendale (es. "retex.it"), mai l'email
o la persona: e' un dato a livello di azienda. Le email personali (gmail,
libero, ...) non vengono registrate. L'utente ne e' informato nel riquadro
dell'email.

I dati restano in memoria e, se LEAD_EVENTI_FILE e' impostata, anche in un
file JSONL (una riga per evento) che viene riletto all'avvio.
"""
from __future__ import annotations

import json
import os
import re
import threading
import time
from collections import defaultdict, deque

MAX_EVENTI_PER_DOMINIO = 200
MAX_DOMINI = 20_000

DOMINI_PERSONALI = {
    "gmail.com", "googlemail.com", "libero.it", "hotmail.com", "hotmail.it", "outlook.com",
    "outlook.it", "live.com", "live.it", "yahoo.com", "yahoo.it", "icloud.com", "me.com",
    "virgilio.it", "tiscali.it", "alice.it", "tim.it", "fastwebnet.it", "email.it", "aruba.it",
    "pec.it", "legalmail.it", "proton.me", "protonmail.com", "msn.com", "inwind.it", "tin.it",
}

# Percorso API -> azione. Solo le funzioni che dicono qualcosa sull'interesse.
AZIONI_PER_PERCORSO = {
    "/api/v1/access/email": "accesso",
    "/api/v1/preventivo/verifica": "verifica_preventivo",
    "/api/v1/preventivo/leggi": "verifica_preventivo",
    "/api/v1/optimize": "analisi_completa",
    "/api/v1/chat/analyze": "analisi_completa",
    "/api/v1/diagnosi": "diagnosi",
    "/api/v1/diagnosi/curva-pod": "diagnosi",
    "/api/v1/diagnosi/profilo-bolletta": "diagnosi",
    "/api/v1/report-cliente": "report_cliente",
    "/api/v1/orchestrazione": "orchestrazione",
    "/api/v1/confronto-costi/calcola": "confronto_costi",
    "/api/v1/progetto-elettrico/dimensiona": "progetto_elettrico",
    "/api/v1/site-scoring": "valuta_sito",
    "/api/v1/carbon/quick": "stima_co2",
    "/api/v1/chat/message": "chat",
}

_RE_DOMINIO = re.compile(r"^(?=.{4,120}$)([a-z0-9-]+\.)+[a-z]{2,24}$")
_eventi: dict = defaultdict(lambda: deque(maxlen=MAX_EVENTI_PER_DOMINIO))
_lock = threading.Lock()
_caricato = False


def dominio_da_email(email: str) -> str:
    """Dominio aziendale dall'email, '' se personale o non valido."""
    dominio = (email or "").strip().lower().rsplit("@", 1)[-1] if "@" in (email or "") else ""
    return normalizza_dominio(dominio)


def normalizza_dominio(dominio: str) -> str:
    d = (dominio or "").strip().lower()
    d = re.sub(r"^https?://", "", d).split("/")[0]
    if d.startswith("www."):
        d = d[4:]
    if not _RE_DOMINIO.match(d) or d in DOMINI_PERSONALI:
        return ""
    return d


def _file() -> str:
    return os.environ.get("LEAD_EVENTI_FILE", "").strip()


def _carica():
    global _caricato
    if _caricato:
        return
    _caricato = True
    percorso = _file()
    if not percorso or not os.path.isfile(percorso):
        return
    try:
        with open(percorso, encoding="utf-8") as f:
            for riga in f:
                try:
                    e = json.loads(riga)
                except json.JSONDecodeError:
                    continue
                d = normalizza_dominio(e.get("dominio", ""))
                if d and e.get("azione"):
                    _eventi[d].append({"azione": str(e["azione"])[:40], "ts": float(e.get("ts", 0))})
    except OSError:
        pass


def registra(dominio: str, azione: str, ts: float | None = None) -> bool:
    d = normalizza_dominio(dominio)
    if not d or not azione:
        return False
    evento = {"azione": str(azione)[:40], "ts": ts if ts is not None else time.time()}
    with _lock:
        _carica()
        if d not in _eventi and len(_eventi) >= MAX_DOMINI:
            return False
        _eventi[d].append(evento)
        percorso = _file()
        if percorso:
            try:
                with open(percorso, "a", encoding="utf-8") as f:
                    f.write(json.dumps({"dominio": d, **evento}) + "\n")
            except OSError:
                pass
    return True


def registra_percorso(dominio: str, percorso: str) -> bool:
    azione = AZIONI_PER_PERCORSO.get(percorso.rstrip("/"))
    return registra(dominio, azione) if azione else False


def eventi_di(dominio: str, giorni: int = 180) -> list[dict]:
    d = normalizza_dominio(dominio)
    if not d:
        return []
    limite = time.time() - giorni * 86400
    with _lock:
        _carica()
        return [e for e in _eventi.get(d, []) if e["ts"] >= limite]


def riepilogo(giorni: int = 180) -> list[dict]:
    """Aziende (domini) che hanno usato il tool, la piu' recente prima."""
    from .punteggio import punteggio_intento
    limite = time.time() - giorni * 86400
    with _lock:
        _carica()
        copia = {d: [e for e in q if e["ts"] >= limite] for d, q in _eventi.items()}
    righe = []
    for d, ev in copia.items():
        if not ev:
            continue
        punti, motivi = punteggio_intento(ev)
        conteggi: dict = {}
        for e in ev:
            conteggi[e["azione"]] = conteggi.get(e["azione"], 0) + 1
        righe.append({"dominio": d, "intento": punti, "motivi": motivi, "azioni": conteggi,
                      "ultimo": max(e["ts"] for e in ev), "eventi": len(ev)})
    return sorted(righe, key=lambda r: -r["ultimo"])


def _azzera():
    """Solo per i test."""
    global _caricato
    with _lock:
        _eventi.clear()
        _caricato = False
