"""
Traduzione in inglese dei testi dell'interfaccia (pulsante EN).

Prima la chiamava il browser direttamente verso l'API di Claude, senza chiave: non
funzionava e avrebbe esposto la chiave se ce l'avessimo messa. Ora la fa il server
con ANTHROPIC_API_KEY. Le stringhe gia' tradotte restano in memoria del processo,
cosi' l'interfaccia statica si traduce una volta sola per riavvio.
"""
from __future__ import annotations

import json
import logging
import os
from typing import Optional

log = logging.getLogger("y35.traduzione")

MODELLO = os.environ.get("TRADUZIONE_MODELLO", "claude-opus-5-5")
MAX_TESTI = 60
MAX_CARATTERI = 600
MAX_CACHE = 20_000

_cache: dict[str, str] = {}
_client = None

_ISTRUZIONI = """Translate these Italian user-interface strings of an EV fleet charging tool into English.
Return one translation per input string, in the same order and the same number of items.
Keep numbers, units, symbols and emojis unchanged. Keep technical terms (kWh, kW, CAPEX, OPEX, TCO, DLM, AC, DC, V1G, V2G, POD, CPMS, MID, IPMVP, ISO) unchanged.
Keep brand names (Y35, JoSa, EV Field Service) unchanged. Keep Italian legal references (DM 28/10/2025, art. 41-sexies, ARERA, F1/F2/F3) unchanged.

Strings:
"""

_SCHEMA = {
    "type": "object",
    "properties": {"traduzioni": {"type": "array", "items": {"type": "string"}}},
    "required": ["traduzioni"],
    "additionalProperties": False,
}


def disponibile() -> bool:
    return bool(os.environ.get("ANTHROPIC_API_KEY", "").strip())


def _cliente():
    global _client
    if _client is None:
        import anthropic
        _client = anthropic.Anthropic(timeout=60.0, max_retries=2)
    return _client


def controlla(testi) -> list[str]:
    if not isinstance(testi, list) or not testi:
        raise ValueError("Campo 'testi' mancante: serve un elenco di stringhe.")
    if len(testi) > MAX_TESTI:
        raise OverflowError(f"Al massimo {MAX_TESTI} testi per richiesta.")
    puliti = []
    for t in testi:
        if not isinstance(t, str):
            raise ValueError("Ogni testo deve essere una stringa.")
        if len(t) > MAX_CARATTERI:
            raise OverflowError(f"Testo troppo lungo (massimo {MAX_CARATTERI} caratteri).")
        puliti.append(t)
    return puliti


def _chiedi(testi: list[str]) -> Optional[list[str]]:
    risposta = _cliente().beta.messages.create(
        model=MODELLO,
        max_tokens=8000,
        betas=["server-side-fallback-2026-07-01"],
        fallbacks="default",
        output_config={"effort": "low", "format": {"type": "json_schema", "schema": _SCHEMA}},
        messages=[{"role": "user", "content": _ISTRUZIONI + json.dumps(testi, ensure_ascii=False)}],
    )
    if risposta.stop_reason == "refusal":
        log.warning("[TRADUZIONE] rifiutata: %s", getattr(risposta, "stop_details", None))
        return None
    testo = next((b.text for b in risposta.content if b.type == "text"), "")
    try:
        out = json.loads(testo).get("traduzioni")
    except (json.JSONDecodeError, AttributeError):
        log.warning("[TRADUZIONE] risposta non JSON: %s", testo[:200])
        return None
    if not isinstance(out, list) or len(out) != len(testi):
        log.warning("[TRADUZIONE] numero di traduzioni diverso: %s invece di %s", len(out or []), len(testi))
        return None
    return [str(x) for x in out]


def traduci(testi: list[str]) -> dict:
    """Traduce i testi mancanti in cache. Se la traduzione non riesce, restituisce
    l'italiano originale per quei testi (la pagina resta leggibile)."""
    testi = controlla(testi)
    mancanti = list(dict.fromkeys(t for t in testi if t.strip() and t not in _cache))
    tradotti = 0
    if mancanti:
        nuovi = _chiedi(mancanti)
        if nuovi:
            if len(_cache) > MAX_CACHE:
                _cache.clear()
            for orig, en in zip(mancanti, nuovi):
                _cache[orig] = en
            tradotti = len(mancanti)
    return {
        "traduzioni": [_cache.get(t, t) for t in testi],
        "nuove": tradotti,
        "da_cache": len(testi) - len(mancanti),
    }
