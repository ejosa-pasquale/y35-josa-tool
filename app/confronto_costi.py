"""Collegamento API <-> josa_core.confronto_costi (Gasolio vs Elettrico, IPMVP opzione B)."""
from __future__ import annotations

from josa_core import confronto_costi as cc
from josa_core.confronto_costi.calcolo import co2_evitata

from . import schemas


def prezzi_riferimento() -> dict:
    return cc.carica_prezzi_riferimento()


def calcola(req: "schemas.ConfrontoCostiRequest") -> dict:
    res = cc.calcola_confronto(req.model_dump())
    if req.includi_co2:
        try:
            res["co2"] = co2_evitata(res)
        except (ValueError, KeyError) as e:  # la CO2 non deve bloccare il confronto dei costi
            res["co2"] = None
            res["avvertenze"].append(f"CO2 evitata non calcolata: {e}")
    return res


def piano(req: "schemas.PianoMVRequest") -> dict:
    return cc.piano_mv(req.model_dump(mode="json"))


def base(req: "schemas.BasePartenzaRequest") -> dict:
    return cc.base_di_partenza(req.model_dump(mode="json"))


def verifica(req: "schemas.VerificaRisparmioRequest") -> dict:
    return cc.verifica_risparmio(req.base.model_dump(mode="json"), req.misura.model_dump(mode="json"))


def report_pdf(req: "schemas.ReportConfrontoRequest") -> bytes:
    from josa_core.confronto_costi.report_pdf import genera_report_pdf
    confronto = calcola(req.confronto)
    piano_mv = cc.piano_mv(req.piano.model_dump(mode="json")) if req.piano else None
    verifica_res = None
    if req.base and req.misura:
        verifica_res = cc.verifica_risparmio(req.base.model_dump(mode="json"), req.misura.model_dump(mode="json"))
    elif req.base:
        cc.ipmvp.controlla_base(req.base.model_dump(mode="json"))
    return genera_report_pdf(cliente=req.cliente, confronto=confronto, piano=piano_mv,
                             base=req.base.model_dump(mode="json") if req.base else None, verifica=verifica_res)
