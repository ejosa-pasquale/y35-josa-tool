"""Lettura automatica delle foto del conducente con Claude (vision).

- leggi_contachilometri: km totali dalla foto del cruscotto.
- leggi_ricevuta: data, kWh e tipo (pubblica o casa) da foto o PDF di una ricevuta
  di ricarica (app del CPO, scontrino, display della wallbox).

Il valore letto e' solo una proposta: il conducente lo conferma o lo corregge
prima del salvataggio, e una correzione resta segnalata nei controlli.

Richiede ANTHROPIC_API_KEY. Modello: MISURA_MODELLO (predefinito claude-opus-5-5).
"""
from __future__ import annotations

import base64
import json
import logging
import os
from typing import Optional

log = logging.getLogger(__name__)

MODELLO = os.environ.get("MISURA_MODELLO", "claude-opus-5-5")
TIPI_IMMAGINE = {"image/jpeg", "image/png", "image/webp", "image/gif"}
MAX_BYTES = 8 * 1024 * 1024

_SCHEMA_KM = {
    "type": "object", "additionalProperties": False,
    "required": ["leggibile", "km", "unita", "nota"],
    "properties": {
        "leggibile": {"type": "boolean", "description": "true se il contachilometri totale si legge con sicurezza"},
        "km": {"type": ["integer", "null"], "description": "Chilometri totali (odometro), non il parziale trip"},
        "unita": {"type": "string", "enum": ["km", "miglia", "non_chiaro"]},
        "nota": {"type": "string", "description": "Breve motivo se illeggibile o dubbio, in italiano"},
    },
}

_SCHEMA_RICEVUTA = {
    "type": "object", "additionalProperties": False,
    "required": ["leggibile", "data", "kwh", "tipo", "operatore", "importo_eur", "nota"],
    "properties": {
        "leggibile": {"type": "boolean"},
        "data": {"type": ["string", "null"], "description": "Data della ricarica AAAA-MM-GG"},
        "kwh": {"type": ["number", "null"], "description": "Energia erogata in kWh"},
        "tipo": {"type": "string", "enum": ["pubblica", "casa", "non_chiaro"],
                 "description": "pubblica = colonnina di un operatore; casa = wallbox o contatore domestico"},
        "operatore": {"type": ["string", "null"]},
        "importo_eur": {"type": ["number", "null"]},
        "nota": {"type": "string"},
    },
}

_ISTR_KM = ("Questa e' la foto del cruscotto di un'auto aziendale. Leggi il contachilometri TOTALE "
            "(odometro, non il contatore parziale 'trip'). Se la cifra non e' leggibile con sicurezza "
            "metti leggibile=false e km=null. Non inventare cifre.")
_ISTR_RICEVUTA = ("Questa e' una ricevuta di ricarica di un'auto elettrica (app o scontrino di un operatore "
                  "di ricarica pubblica, oppure display o app di una wallbox domestica). Estrai data della "
                  "ricarica, energia in kWh, tipo (pubblica o casa), operatore e importo. Se un dato non c'e' "
                  "mettilo a null. Non inventare valori.")


def disponibile() -> bool:
    return bool(os.environ.get("ANTHROPIC_API_KEY", "").strip())


_client = None


def _cliente():
    global _client
    if _client is None:
        import anthropic
        _client = anthropic.Anthropic(timeout=90.0, max_retries=2)
    return _client


def _blocco(dati: bytes, media_type: str) -> dict:
    b64 = base64.standard_b64encode(dati).decode("ascii")
    if media_type == "application/pdf":
        return {"type": "document", "source": {"type": "base64", "media_type": media_type, "data": b64}}
    return {"type": "image", "source": {"type": "base64", "media_type": media_type, "data": b64}}


def _chiedi(dati: bytes, media_type: str, istruzioni: str, schema: dict) -> Optional[dict]:
    risposta = _cliente().beta.messages.create(
        model=MODELLO,
        max_tokens=2000,
        betas=["server-side-fallback-2026-07-01"],
        fallbacks="default",
        output_config={"effort": "low", "format": {"type": "json_schema", "schema": schema}},
        messages=[{"role": "user", "content": [_blocco(dati, media_type), {"type": "text", "text": istruzioni}]}],
    )
    if risposta.stop_reason == "refusal":
        log.warning("[MISURA] lettura rifiutata: %s", getattr(risposta, "stop_details", None))
        return None
    testo = next((b.text for b in risposta.content if b.type == "text"), "")
    try:
        return json.loads(testo)
    except json.JSONDecodeError:
        log.warning("[MISURA] risposta non JSON: %s", testo[:200])
        return None


def controlla_file(dati: bytes, media_type: str, pdf_ammesso: bool) -> None:
    if not dati:
        raise ValueError("File vuoto.")
    if len(dati) > MAX_BYTES:
        raise ValueError("Foto troppo grande (massimo 8 MB).")
    ammessi = TIPI_IMMAGINE | ({"application/pdf"} if pdf_ammesso else set())
    if media_type not in ammessi:
        raise ValueError("Formato non supportato: usa una foto JPG o PNG" + (" o un PDF." if pdf_ammesso else "."))


def leggi_contachilometri(dati: bytes, media_type: str) -> dict:
    controlla_file(dati, media_type, pdf_ammesso=False)
    out = _chiedi(dati, media_type, _ISTR_KM, _SCHEMA_KM)
    if not out:
        return {"leggibile": False, "km": None, "unita": "non_chiaro", "nota": "Lettura automatica non riuscita: inserisci i km a mano."}
    if out.get("unita") == "miglia" and out.get("km"):
        out["nota"] = (out.get("nota") or "") + " Valore in miglia convertito in km."
        out["km"] = round(out["km"] * 1.609344)
        out["unita"] = "km"
    return out


def leggi_ricevuta(dati: bytes, media_type: str) -> dict:
    controlla_file(dati, media_type, pdf_ammesso=True)
    out = _chiedi(dati, media_type, _ISTR_RICEVUTA, _SCHEMA_RICEVUTA)
    if not out:
        return {"leggibile": False, "data": None, "kwh": None, "tipo": "non_chiaro", "operatore": None,
                "importo_eur": None, "nota": "Lettura automatica non riuscita: inserisci i dati a mano."}
    return out
