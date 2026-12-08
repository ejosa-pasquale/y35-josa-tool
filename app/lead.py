"""Ricerca lead (solo team Y35): pagina /lead e API /api/v1/lead/*.

Tutto richiede il token del team (password ACCESS_PASSWORD_INTERNA). La ricerca
web usa ANTHROPIC_API_KEY e gira in background: si avvia, poi si interroga lo
stato finche' non e' completata.
"""
from __future__ import annotations

import os
import re
from concurrent.futures import ThreadPoolExecutor

from fastapi import APIRouter, Depends, Header, HTTPException
from fastapi.responses import FileResponse, Response
from pydantic import BaseModel, Field

from app import auth
from josa_core.lead import eventi, punteggio, ricerca

router = APIRouter()

FRONTEND_LEAD = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "frontend", "lead.html")
PARALLELE = 3
MAX_AZIENDE = 20


def richiede_team(x_access_token: str = Header(default="")):
    if not auth.token_interno(x_access_token):
        raise HTTPException(status_code=403, detail="Funzione riservata al team Y35: entra con la password del team.")


class AziendaIn(BaseModel):
    nome: str = Field(min_length=2, max_length=160)
    comune: str = Field(default="", max_length=80)


class AziendeRequest(BaseModel):
    aziende: list[AziendaIn] = Field(min_length=1, max_length=MAX_AZIENDE)


class ScopriRequest(BaseModel):
    regione: str = Field(min_length=3, max_length=40)
    settore: str = Field(default="", max_length=120)
    quante: int = Field(default=8, ge=1, le=15)
    escludi: list[str] = Field(default_factory=list, max_length=50)


class ExcelRequest(BaseModel):
    righe: list[dict] = Field(max_length=200)


def _riga(scheda: dict) -> dict:
    scheda = dict(scheda)
    scheda["punteggio"] = punteggio.calcola(scheda, eventi.eventi_di(scheda.get("sito_web") or ""))
    return scheda


def _analizza(stato: dict, aziende: list[dict]):
    stato["fase"] = f"Analizzo {len(aziende)} aziende"
    stato["totale"] = len(aziende)

    def una(a):
        riga = _riga(ricerca.scheda_azienda(a["nome"], a.get("comune", "")))
        if a.get("motivo"):
            riga["motivo_scoperta"] = a["motivo"]
        stato["righe"].append(riga)
        stato["fase"] = f"Analizzate {len(stato['righe'])} di {len(aziende)}"

    with ThreadPoolExecutor(max_workers=PARALLELE) as pool:
        list(pool.map(una, aziende))
    stato["righe"].sort(key=lambda r: -r["punteggio"]["totale"])


def _controlla_chiave():
    if not ricerca.disponibile():
        raise HTTPException(status_code=503, detail="Ricerca web non configurata: manca ANTHROPIC_API_KEY sul server.")


@router.get("/lead", include_in_schema=False)
def pagina_lead():
    if not os.path.isfile(FRONTEND_LEAD):
        raise HTTPException(status_code=404, detail="frontend/lead.html non trovato.")
    return FileResponse(FRONTEND_LEAD, headers={"Cache-Control": "no-cache"})


@router.get("/api/v1/lead/stato", tags=["lead"])
def lead_stato(_=Depends(richiede_team)):
    return {"ricerca_disponibile": ricerca.disponibile(), "uso_tool_salvato_su_file": bool(os.environ.get("LEAD_EVENTI_FILE")),
            "modello": ricerca.MODELLO, "max_aziende": MAX_AZIENDE}


@router.post("/api/v1/lead/aziende", tags=["lead"])
def lead_aziende(req: AziendeRequest, _=Depends(richiede_team), __=Depends(auth.limite_claude)):
    _controlla_chiave()
    aziende = [{"nome": a.nome.strip(), "comune": a.comune.strip()} for a in req.aziende]
    return {"id": ricerca.avvia(lambda stato: _analizza(stato, aziende))}


@router.post("/api/v1/lead/scopri", tags=["lead"])
def lead_scopri(req: ScopriRequest, _=Depends(richiede_team), __=Depends(auth.limite_claude)):
    _controlla_chiave()

    def lavoro(stato):
        stato["fase"] = f"Cerco aziende in {req.regione}"
        candidate = ricerca.trova_aziende(req.regione, req.settore, req.quante, req.escludi)
        stato["candidate"] = candidate
        if candidate:
            _analizza(stato, candidate)

    return {"id": ricerca.avvia(lavoro)}


@router.get("/api/v1/lead/ricerca/{rid}", tags=["lead"])
def lead_ricerca(rid: str, _=Depends(richiede_team)):
    if not re.fullmatch(r"[0-9a-f]{16}", rid):
        raise HTTPException(status_code=404, detail="Ricerca non trovata.")
    stato = ricerca.stato_ricerca(rid)
    if not stato:
        raise HTTPException(status_code=404, detail="Ricerca non trovata (il server potrebbe essere stato riavviato).")
    return stato


@router.get("/api/v1/lead/uso-tool", tags=["lead"])
def lead_uso_tool(_=Depends(richiede_team)):
    return {"aziende": eventi.riepilogo()}


@router.post("/api/v1/lead/excel", tags=["lead"])
def lead_excel(req: ExcelRequest, _=Depends(richiede_team)):
    from josa_core.lead.excel import foglio
    return Response(foglio(req.righe),
                    media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                    headers={"Content-Disposition": 'attachment; filename="y35-lead.xlsx"'})
