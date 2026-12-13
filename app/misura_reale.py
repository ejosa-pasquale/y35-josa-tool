"""Misura reale della CO2 risparmiata dalle auto su strada.

Due pagine:
  /misura  team Y35: flotta (auto, gruppi, badge), import sessioni colonnine
           (CSV del CPMS/OCPP), link per i conducenti, risultato mensile della CO2
           con la metodologia ex-post del modulo carbon, archivio scaricabile.
  /auto    conducente (link personale per auto): foto mensile del contachilometri
           letta in automatico e ricevute delle ricariche pubbliche e di casa.

Archivio: una cartella per flotta sotto MISURA_DIR (disco persistente su Render).
  flotta.json     auto, gruppi, impostazioni
  eventi.jsonl    letture km, ricevute, annullamenti (solo aggiunte: storico completo)
  sessioni.jsonl  sessioni delle colonnine (deduplicate per transactionId)
  allegati/       foto e ricevute, nominate con la loro impronta SHA-256
Senza MISURA_DIR i dati vanno in una cartella temporanea e si perdono al riavvio:
la pagina del team lo segnala e permette di scaricare l'archivio.
"""
from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import io
import json
import os
import re
import secrets
import tempfile
import threading
import zipfile
from datetime import date, datetime
from typing import Literal, Optional
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, Header, HTTPException, Request
from fastapi.responses import FileResponse, Response
from pydantic import BaseModel, Field

from app import auth, schemas
from app.lead import richiede_team
from josa_core.carbon import lettura_foto, misura_reale
from josa_core.carbon.monitoring import leggi_sessioni_csv

router = APIRouter()

FRONTEND = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "frontend")
FUSO = ZoneInfo("Europe/Rome")
_RE_ID = re.compile(r"^[a-f0-9]{10}$")
_RE_SHA = re.compile(r"^[a-f0-9]{64}$")
_lock = threading.RLock()
_TMP = os.path.join(tempfile.gettempdir(), "y35-misura")
ESTENSIONI = {"image/jpeg": "jpg", "image/png": "png", "image/webp": "webp", "image/gif": "gif", "application/pdf": "pdf"}


# ---------------- archivio su disco ----------------

def cartella_base() -> str:
    return os.environ.get("MISURA_DIR", "").strip() or _TMP


def persistente() -> bool:
    return bool(os.environ.get("MISURA_DIR", "").strip())


def _dir(fid: str) -> str:
    if not _RE_ID.match(fid or ""):
        raise HTTPException(status_code=404, detail="Flotta non trovata.")
    return os.path.join(cartella_base(), "flotte", fid)


def _leggi_json(path: str, default):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, json.JSONDecodeError):
        return default


def _scrivi_json(path: str, dati) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(dati, f, ensure_ascii=False, indent=1, default=str)
    os.replace(tmp, path)


def _righe(path: str) -> list[dict]:
    out = []
    try:
        with open(path, encoding="utf-8") as f:
            for r in f:
                try:
                    out.append(json.loads(r))
                except json.JSONDecodeError:
                    continue
    except OSError:
        pass
    return out


def _aggiungi(path: str, righe: list[dict]) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "a", encoding="utf-8") as f:
        for r in righe:
            f.write(json.dumps(r, ensure_ascii=False, default=str) + "\n")


def flotta(fid: str) -> dict:
    f = _leggi_json(os.path.join(_dir(fid), "flotta.json"), None)
    if not f:
        raise HTTPException(status_code=404, detail="Flotta non trovata.")
    return f


def eventi_validi(fid: str) -> list[dict]:
    """Eventi meno quelli annullati dal team."""
    ev = _righe(os.path.join(_dir(fid), "eventi.jsonl"))
    annullati = {e["evento_id"] for e in ev if e.get("tipo") == "annullamento"}
    return [e for e in ev if e.get("tipo") != "annullamento" and e.get("id") not in annullati]


def sessioni(fid: str) -> list[dict]:
    return _righe(os.path.join(_dir(fid), "sessioni.jsonl"))


def salva_allegato(fid: str, dati: bytes, media_type: str, meta: dict) -> str:
    sha = hashlib.sha256(dati).hexdigest()
    cart = os.path.join(_dir(fid), "allegati")
    os.makedirs(cart, exist_ok=True)
    path = os.path.join(cart, f"{sha}.{ESTENSIONI[media_type]}")
    if not os.path.exists(path):
        with open(path, "wb") as f:
            f.write(dati)
    _scrivi_json(os.path.join(cart, f"{sha}.json"), {"media_type": media_type, **meta})
    return sha


def meta_allegato(fid: str, sha: str) -> dict:
    if not _RE_SHA.match(sha or ""):
        raise HTTPException(status_code=404, detail="Foto non trovata.")
    m = _leggi_json(os.path.join(_dir(fid), "allegati", f"{sha}.json"), None)
    if m is None:
        raise HTTPException(status_code=404, detail="Foto non trovata: caricala di nuovo.")
    return m


def ora() -> datetime:
    return datetime.now(FUSO)


# ---------------- link del conducente ----------------

def _firma(fid: str, targa: str) -> str:
    return hmac.new(auth._secret().encode(), f"misura|{fid}|{targa}".encode(), hashlib.sha256).hexdigest()[:24]


def token_conducente(fid: str, targa: str) -> str:
    t = misura_reale.norm_targa(targa)
    return f"{fid}.{t}.{_firma(fid, t)}"


def richiede_conducente(x_conducente: str = Header(default="")) -> tuple[str, str]:
    try:
        fid, targa, firma = x_conducente.split(".")
    except ValueError:
        raise HTTPException(status_code=401, detail="Link non valido: chiedi un nuovo link al referente della flotta.")
    if not hmac.compare_digest(firma, _firma(fid, targa)):
        raise HTTPException(status_code=401, detail="Link non valido: chiedi un nuovo link al referente della flotta.")
    f = flotta(fid)
    if targa not in {misura_reale.norm_targa(v["targa"]) for v in f.get("veicoli", [])}:
        raise HTTPException(status_code=401, detail="Questa auto non e' piu' nella flotta monitorata.")
    auth._limite("misura:" + x_conducente, 120, 3600)
    return fid, targa


# ---------------- modelli ----------------

class VeicoloIn(BaseModel):
    targa: str = Field(min_length=2, max_length=16)
    gruppo: str = Field(default="Flotta", min_length=1, max_length=60)
    conducente: str = Field(default="", max_length=80)
    badge: list[str] = Field(default_factory=list, max_length=10, description="idTag RFID usati sulle colonnine aziendali")
    consumo_kwh_km: Optional[float] = Field(default=None, gt=0.05, le=1.0, description="Consumo alla presa; vuoto = quello del gruppo")


class GruppoIn(BaseModel):
    baseline_km_l: float = Field(default=10.0, gt=0, le=40, description="km/L dell'auto a combustione sostituita")
    baseline_combustibile: Literal["diesel", "benzina"] = "diesel"
    consumo_kwh_km: float = Field(default=0.20, gt=0.05, le=1.0, description="Consumo di riferimento alla presa (kWh/km)")


class StudioIn(BaseModel):
    """Lo studio da cui nasce la flotta: stima ex-ante della CO2 e gruppi (km, consumi)."""
    salvato: Optional[str] = Field(default=None, max_length=40)
    co2_t_anno: float = Field(ge=0, le=1e6, description="CO2 evitata netta stimata dallo studio (t/anno, KPI co2)")
    km_l: Optional[float] = Field(default=None, gt=0, le=40)
    gruppi: list[dict] = Field(default_factory=list, max_length=50)


class FlottaIn(BaseModel):
    nome: str = Field(min_length=2, max_length=120)
    studio: Optional[StudioIn] = None
    veicoli: list[VeicoloIn] = Field(min_length=1, max_length=2000)
    gruppi: dict[str, GruppoIn] = Field(default_factory=dict)
    colonnine_mid: bool = Field(default=False, description="Le colonnine aziendali hanno contatore MID: kWh delle sessioni con incertezza 1%")


class SessioniIn(BaseModel):
    csv_text: str = Field(max_length=20_000_000)


class FuelCardIn(BaseModel):
    """Export fuel card dei 12 mesi prima dell'elettrificazione (stesso formato di /api/v1/carbon/baseline/import)."""
    csv_text: str = Field(max_length=20_000_000)
    data_inizio_progetto: Optional[date] = None


class LetturaTeamIn(BaseModel):
    targa: str
    data: date
    km: float = Field(ge=0, le=2_000_000)
    nota: str = Field(default="", max_length=300)


class RisultatoIn(BaseModel):
    carbon: schemas.CarbonAssumptionsIn = Field(default_factory=schemas.CarbonAssumptionsIn)
    mese_da: Optional[str] = Field(default=None, pattern=r"^\d{4}-\d{2}$")
    mese_a: Optional[str] = Field(default=None, pattern=r"^\d{4}-\d{2}$")
    proponente: Optional[schemas.CarbonProponente] = None


class FotoIn(BaseModel):
    file_base64: str = Field(max_length=12_000_000)
    media_type: str = Field(max_length=40)


class KmIn(BaseModel):
    foto_sha: str
    km: float = Field(ge=0, le=2_000_000)


class RicevutaIn(BaseModel):
    foto_sha: str
    data: date
    kwh: float = Field(gt=0, le=300)
    tipo: Literal["pubblica", "casa"]
    importo_eur: Optional[float] = Field(default=None, ge=0, le=2000)
    operatore: str = Field(default="", max_length=80)


class ArchivioIn(BaseModel):
    zip_base64: str = Field(max_length=200_000_000)


def _decodifica(b64: str) -> bytes:
    try:
        return base64.b64decode(b64.split(",")[-1], validate=False)
    except (binascii.Error, ValueError):
        raise HTTPException(status_code=422, detail="Il file caricato non e' leggibile.")


# ---------------- pagine ----------------

@router.get("/misura", include_in_schema=False)
def pagina_misura():
    return FileResponse(os.path.join(FRONTEND, "misura.html"), headers={"Cache-Control": "no-cache"})


@router.get("/auto", include_in_schema=False)
def pagina_auto():
    return FileResponse(os.path.join(FRONTEND, "auto.html"), headers={"Cache-Control": "no-cache"})


# ---------------- API team ----------------

def _flotta_dati(req: FlottaIn, fid: str, creata: str, baseline_storica: Optional[dict] = None,
                 studio: Optional[dict] = None) -> dict:
    veicoli, viste = [], set()
    for v in req.veicoli:
        t = misura_reale.norm_targa(v.targa)
        if t in viste:
            raise HTTPException(status_code=422, detail=f"Targa ripetuta: {t}.")
        viste.add(t)
        veicoli.append({**v.model_dump(), "targa": t, "badge": [misura_reale.norm_badge(b) for b in v.badge if b.strip()]})
    gruppi = {g: (req.gruppi.get(g) or GruppoIn()).model_dump() for g in sorted({v["gruppo"] for v in veicoli})}
    return {"id": fid, "nome": req.nome, "creata": creata, "aggiornata": ora().isoformat(),
            "baseline_storica": baseline_storica or {},
            "veicoli": veicoli, "gruppi": gruppi, "colonnine_mid": req.colonnine_mid,
            "studio": req.studio.model_dump() if req.studio else studio}


@router.get("/api/v1/misura/flotte", tags=["misura reale"])
def elenco_flotte(_=Depends(richiede_team)):
    base = os.path.join(cartella_base(), "flotte")
    out = []
    for fid in sorted(os.listdir(base)) if os.path.isdir(base) else []:
        f = _leggi_json(os.path.join(base, fid, "flotta.json"), None)
        if f:
            out.append({"id": fid, "nome": f["nome"], "veicoli": len(f["veicoli"]), "creata": f.get("creata")})
    return {"flotte": out, "archivio_persistente": persistente()}


@router.post("/api/v1/misura/flotte", tags=["misura reale"])
def crea_flotta(req: FlottaIn, _=Depends(richiede_team)):
    fid = secrets.token_hex(5)
    with _lock:
        _scrivi_json(os.path.join(_dir(fid), "flotta.json"), _flotta_dati(req, fid, ora().isoformat()))
    return stato_flotta(fid)


@router.put("/api/v1/misura/flotte/{fid}", tags=["misura reale"])
def aggiorna_flotta(fid: str, req: FlottaIn, _=Depends(richiede_team)):
    with _lock:
        vecchia = flotta(fid)
        _scrivi_json(os.path.join(_dir(fid), "flotta.json"), _flotta_dati(req, fid, vecchia.get("creata", ""),
                                                                                vecchia.get("baseline_storica"), vecchia.get("studio")))
    return stato_flotta(fid)


@router.get("/api/v1/misura/flotte/{fid}", tags=["misura reale"])
def leggi_flotta(fid: str, _=Depends(richiede_team)):
    return stato_flotta(fid)


def stato_flotta(fid: str) -> dict:
    f = flotta(fid)
    ev = eventi_validi(fid)
    oggi = ora().date()
    mancanti = set(misura_reale.mese_corrente_mancanti(f, [e for e in ev if e["tipo"] == "lettura_km"], oggi))
    auto = []
    for v in f["veicoli"]:
        mie = [e for e in ev if e.get("targa") == v["targa"]]
        km = sorted((e for e in mie if e["tipo"] == "lettura_km"), key=lambda e: e["data"])
        auto.append({**v, "token": token_conducente(fid, v["targa"]),
                     "letture": len(km), "ultima_lettura": km[-1] if km else None,
                     "ricevute": sum(1 for e in mie if e["tipo"] == "ricevuta"),
                     "foto_mese_mancante": v["targa"] in mancanti})
    ss = sessioni(fid)
    return {**f, "veicoli": auto, "archivio_persistente": persistente(),
            "sessioni": {"numero": len(ss), "kwh": round(sum(float(s["kwh"]) for s in ss), 2),
                         "da": min((s["data"] for s in ss), default=None), "a": max((s["data"] for s in ss), default=None)},
            "eventi": sorted(ev, key=lambda e: e.get("ts", ""), reverse=True)[:200]}


@router.post("/api/v1/misura/flotte/{fid}/sessioni", tags=["misura reale"])
def importa_sessioni(fid: str, req: SessioniIn, _=Depends(richiede_team)):
    """Export sessioni del CPMS (OCPP): le sessioni si aggiungono a quelle gia' importate;
    quelle gia' presenti (stesso transactionId o stessi inizio, badge, colonnina, kWh) si saltano."""
    try:
        nuove, scartate, _r, col = leggi_sessioni_csv(req.csv_text)
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e))
    if "id_tag" not in col:
        raise HTTPException(status_code=422, detail="Nel file manca la colonna del badge (idTag): senza non si puo' "
                                                    "attribuire la ricarica all'auto.")
    with _lock:
        f = flotta(fid)
        esistenti = sessioni(fid)

        def chiave(s):
            return ("tx", s["tx_id"]) if s.get("tx_id") else ("s", s["inizio"], s["id_tag"], s["colonnina"], round(float(s["kwh"]), 3))
        viste = {chiave(s) for s in esistenti}
        da_salvare, duplicate = [], 0
        for s in nuove:
            s = {**s, "data": s["data"].isoformat(), "id_tag": misura_reale.norm_badge(s["id_tag"]), "importata": ora().isoformat()}
            if chiave(s) in viste:
                duplicate += 1
                continue
            viste.add(chiave(s))
            da_salvare.append(s)
        _aggiungi(os.path.join(_dir(fid), "sessioni.jsonl"), da_salvare)
    badge = {b for v in f["veicoli"] for b in v.get("badge", [])}
    ignoti = [s for s in da_salvare if s["id_tag"] not in badge]
    return {"nuove": len(da_salvare), "gia_presenti": duplicate, "scartate": scartate,
            "kwh_nuove": round(sum(s["kwh"] for s in da_salvare), 2),
            "non_attribuite": {"sessioni": len(ignoti), "kwh": round(sum(s["kwh"] for s in ignoti), 2),
                               "badge": sorted({s["id_tag"] or "senza badge" for s in ignoti})[:30]},
            "colonne_riconosciute": {k: _r[0][i] for k, i in col.items()}}


@router.post("/api/v1/misura/flotte/{fid}/baseline", tags=["misura reale"])
def baseline_fuel_card(fid: str, req: FuelCardIn, _=Depends(richiede_team)):
    """Baseline storica misurata (km/L per gruppo dalla fuel card): sostituisce il km/L dichiarato
    e rende il risultato idoneo alla verifica. Le targhe si assegnano ai gruppi dalla flotta."""
    from josa_core.carbon.monitoring import import_fuel_card_csv
    with _lock:
        f = flotta(fid)
        assegnazione = {v["targa"]: v["gruppo"] for v in f["veicoli"]}
        try:
            out = import_fuel_card_csv(req.csv_text, assegnazione, req.data_inizio_progetto)
        except ValueError as e:
            raise HTTPException(status_code=422, detail=str(e))
        f["baseline_storica"] = {g: v for g, v in out["per_gruppo"].items() if v.get("km_l")}
        f["aggiornata"] = ora().isoformat()
        _scrivi_json(os.path.join(_dir(fid), "flotta.json"), f)
    return out


@router.post("/api/v1/misura/flotte/{fid}/letture", tags=["misura reale"])
def lettura_team(fid: str, req: LetturaTeamIn, _=Depends(richiede_team)):
    """Lettura inserita dal team (es. km alla consegna dell'auto, dal verbale)."""
    f = flotta(fid)
    t = misura_reale.norm_targa(req.targa)
    if t not in {v["targa"] for v in f["veicoli"]}:
        raise HTTPException(status_code=422, detail=f"Targa {t} non in flotta.")
    ev = {"id": secrets.token_hex(6), "tipo": "lettura_km", "targa": t, "data": req.data.isoformat(), "km": req.km,
          "fonte": "team", "nota": req.nota, "ts": ora().isoformat()}
    with _lock:
        _aggiungi(os.path.join(_dir(fid), "eventi.jsonl"), [ev])
    return ev


@router.post("/api/v1/misura/flotte/{fid}/eventi/{eid}/annulla", tags=["misura reale"])
def annulla_evento(fid: str, eid: str, _=Depends(richiede_team)):
    """Annulla una lettura o una ricevuta sbagliata. L'originale resta nello storico."""
    if eid not in {e.get("id") for e in eventi_validi(fid)}:
        raise HTTPException(status_code=404, detail="Evento non trovato.")
    with _lock:
        _aggiungi(os.path.join(_dir(fid), "eventi.jsonl"),
                  [{"id": secrets.token_hex(6), "tipo": "annullamento", "evento_id": eid, "ts": ora().isoformat()}])
    return {"annullato": eid}


@router.get("/api/v1/misura/flotte/{fid}/allegati/{sha}", tags=["misura reale"])
def allegato(fid: str, sha: str, _=Depends(richiede_team)):
    m = meta_allegato(fid, sha)
    path = os.path.join(_dir(fid), "allegati", f"{sha}.{ESTENSIONI[m['media_type']]}")
    return FileResponse(path, media_type=m["media_type"])


def calcola(fid: str, req: RisultatoIn) -> dict:
    from app import engine
    from josa_core.carbon.monitoring import quantify_ex_post
    f = flotta(fid)
    ev = eventi_validi(fid)
    agg = misura_reale.aggrega(f, [e for e in ev if e["tipo"] == "lettura_km"],
                               [e for e in ev if e["tipo"] == "ricevuta"], sessioni(fid), req.mese_da, req.mese_a)
    gruppi = misura_reale.gruppi_per_quantificazione(f)
    out = {"aggregazione": agg, "risultato": None, "richiesta_ex_post": None, "studio": confronto_studio(f, agg)}
    if not agg["periodi"]:
        return out
    periodi_api = [{k: v for k, v in p.items() if k not in ("kwh_stimati_non_documentati", "kwh_casa_ricevute")}
                   for p in agg["periodi"]]
    prop = req.proponente.model_dump() if req.proponente is not None else None
    storico = f.get("baseline_storica") or None
    out["risultato"] = quantify_ex_post(gruppi, 10.0, [dict(p) for p in periodi_api],
                                        engine._carbon_assumptions(req.carbon), baseline_storica=storico, proponente=prop)
    # Stessa richiesta per /api/v1/carbon/ex-post e /api/v1/carbon/evidence-pack (riproducibile)
    gruppi_req = [{"gruppo": g["gruppo"], "profilo": "Custom", "n_veicoli": g["n_veicoli"], "km_per_giro": 0,
                   "giri_per_veicolo_giorno": 0, "baseline_km_l": g["baseline_km_l"],
                   "baseline_combustibile": g["baseline_combustibile"]} for g in gruppi]
    out["richiesta_ex_post"] = {
        "gruppi": gruppi_req, "carbon": req.carbon.model_dump(mode="json"),
        "periodi": [{**p, "periodo_da": p["periodo_da"].isoformat(), "periodo_a": p["periodo_a"].isoformat()} for p in periodi_api],
        **({"proponente": prop} if prop else {}),
        **({"baseline_storica": storico} if storico else {}),
    }
    return out


def confronto_studio(f: dict, agg: dict) -> Optional[dict]:
    """Stima dello studio (ex-ante) e la stessa stima riportata ai giorni misurati, per il confronto.
    Finche' non ci sono misure vale la stima dello studio."""
    st = f.get("studio")
    if not st:
        return None
    giorni = sum((p["periodo_a"] - p["periodo_da"]).days + 1 for p in agg["periodi"])
    return {"co2_t_anno": st["co2_t_anno"], "salvato": st.get("salvato"), "giorni_misurati": giorni,
            "co2_t_stessi_giorni": round(st["co2_t_anno"] * giorni / 365.0, 3) if giorni else None}


@router.post("/api/v1/misura/flotte/{fid}/risultato", tags=["misura reale"])
def risultato(fid: str, req: RisultatoIn, _=Depends(richiede_team)):
    try:
        return calcola(fid, req)
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e))


@router.get("/api/v1/misura/flotte/{fid}/archivio", tags=["misura reale"])
def scarica_archivio(fid: str, _=Depends(richiede_team)):
    cart = _dir(fid)
    flotta(fid)
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for radice, _d, files in os.walk(cart):
            for nome in files:
                if nome.endswith(".tmp"):
                    continue
                p = os.path.join(radice, nome)
                z.write(p, os.path.join(fid, os.path.relpath(p, cart)))
    return Response(buf.getvalue(), media_type="application/zip",
                    headers={"Content-Disposition": f'attachment; filename="Y35-misura-{fid}-{ora():%Y%m%d}.zip"'})


@router.post("/api/v1/misura/archivio", tags=["misura reale"])
def carica_archivio(req: ArchivioIn, _=Depends(richiede_team)):
    """Ripristina un archivio scaricato (es. dopo un riavvio senza disco persistente).
    I file gia' presenti non si sovrascrivono, gli eventi e le sessioni si uniscono."""
    try:
        z = zipfile.ZipFile(io.BytesIO(_decodifica(req.zip_base64)))
    except zipfile.BadZipFile:
        raise HTTPException(status_code=422, detail="Il file non e' un archivio Y35 valido.")
    ammessi = re.compile(r"^([a-f0-9]{10})/(flotta\.json|eventi\.jsonl|sessioni\.jsonl|allegati/[a-f0-9]{64}\.(jpg|png|webp|gif|pdf|json))$")
    flotte = set()
    with _lock:
        for nome in z.namelist():
            m = ammessi.match(nome)
            if not m:
                continue
            fid, rel = m.group(1), m.group(2)
            flotte.add(fid)
            dest = os.path.join(_dir(fid), rel)
            dati = z.read(nome)
            if rel.endswith(".jsonl"):
                presenti = {json.dumps(r, sort_keys=True) for r in _righe(dest)}
                nuove = []
                for r in dati.decode("utf-8").splitlines():
                    try:
                        obj = json.loads(r)
                    except json.JSONDecodeError:
                        continue
                    if json.dumps(obj, sort_keys=True) not in presenti:
                        nuove.append(obj)
                _aggiungi(dest, nuove)
            elif not os.path.exists(dest):
                os.makedirs(os.path.dirname(dest), exist_ok=True)
                with open(dest, "wb") as f:
                    f.write(dati)
    return {"flotte": sorted(flotte)}


# ---------------- API conducente ----------------

@router.get("/api/v1/misura/conducente", tags=["misura reale"])
def conducente(c=Depends(richiede_conducente)):
    fid, targa = c
    f = flotta(fid)
    v = next(x for x in f["veicoli"] if x["targa"] == targa)
    mie = sorted((e for e in eventi_validi(fid) if e.get("targa") == targa),
                 key=lambda e: (e.get("data", ""), e.get("ts", "")), reverse=True)
    km = [e for e in mie if e["tipo"] == "lettura_km"]
    oggi = ora().date()
    return {"flotta": f["nome"], "targa": targa, "conducente": v.get("conducente", ""),
            "foto_mese_fatta": any(e["data"][:7] == oggi.strftime("%Y-%m") for e in km),
            "ultimo_km": max((e["km"] for e in km), default=None),
            "storico": [{k: e.get(k) for k in ("tipo", "data", "km", "kwh", "tipo_ricarica", "ts")} for e in mie[:24]],
            "lettura_automatica": lettura_foto.disponibile()}


def _leggi_foto(fid: str, targa: str, req: FotoIn, tipo: str) -> dict:
    dati = _decodifica(req.file_base64)
    try:
        lettura_foto.controlla_file(dati, req.media_type, pdf_ammesso=(tipo == "ricevuta"))
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e))
    lettura = None
    if lettura_foto.disponibile():
        auth._limite(f"misura-claude:{fid}:{targa}", 20, 3600)
        try:
            lettura = (lettura_foto.leggi_contachilometri if tipo == "km" else lettura_foto.leggi_ricevuta)(dati, req.media_type)
        except Exception:  # la foto resta salvata: il conducente inserisce il dato a mano
            lettura = None
    sha = salva_allegato(fid, dati, req.media_type, {"targa": targa, "tipo": tipo, "caricata": ora().isoformat(),
                                                     "lettura_automatica": lettura})
    return {"foto_sha": sha, "lettura": lettura}


@router.post("/api/v1/misura/conducente/leggi-km", tags=["misura reale"])
def leggi_km(req: FotoIn, c=Depends(richiede_conducente)):
    return _leggi_foto(*c, req, "km")


@router.post("/api/v1/misura/conducente/leggi-ricevuta", tags=["misura reale"])
def leggi_ricevuta(req: FotoIn, c=Depends(richiede_conducente)):
    return _leggi_foto(*c, req, "ricevuta")


@router.post("/api/v1/misura/conducente/km", tags=["misura reale"])
def salva_km(req: KmIn, c=Depends(richiede_conducente)):
    fid, targa = c
    m = meta_allegato(fid, req.foto_sha)
    if m.get("targa") != targa or m.get("tipo") != "km":
        raise HTTPException(status_code=422, detail="Foto non valida per questa auto: caricala di nuovo.")
    precedenti = [e for e in eventi_validi(fid) if e.get("targa") == targa and e["tipo"] == "lettura_km"]
    ultimo = max((float(e["km"]) for e in precedenti), default=None)
    if ultimo is not None and req.km < ultimo:
        raise HTTPException(status_code=422, detail=f"I km sono meno dell'ultima lettura ({ultimo:,.0f} km)".replace(",", ".")
                                                    + ": controlla la cifra.")
    letto = (m.get("lettura_automatica") or {}).get("km")
    ev = {"id": secrets.token_hex(6), "tipo": "lettura_km", "targa": targa, "data": ora().date().isoformat(),
          "km": req.km, "fonte": "foto_conducente", "foto_sha": req.foto_sha, "km_letti_da_foto": letto,
          "corretto_a_mano": letto is not None and abs(float(letto) - req.km) >= 1, "ts": ora().isoformat()}
    with _lock:
        _aggiungi(os.path.join(_dir(fid), "eventi.jsonl"), [ev])
    return ev


@router.post("/api/v1/misura/conducente/ricevuta", tags=["misura reale"])
def salva_ricevuta(req: RicevutaIn, c=Depends(richiede_conducente)):
    fid, targa = c
    m = meta_allegato(fid, req.foto_sha)
    if m.get("targa") != targa or m.get("tipo") != "ricevuta":
        raise HTTPException(status_code=422, detail="Ricevuta non valida per questa auto: caricala di nuovo.")
    oggi = ora().date()
    if req.data > oggi or (oggi - req.data).days > 400:
        raise HTTPException(status_code=422, detail="La data della ricarica non e' plausibile.")
    doppia = [e for e in eventi_validi(fid) if e["tipo"] == "ricevuta" and e.get("foto_sha") == req.foto_sha]
    if doppia:
        raise HTTPException(status_code=422, detail="Questa ricevuta e' gia' stata caricata.")
    letta = m.get("lettura_automatica") or {}
    ev = {"id": secrets.token_hex(6), "tipo": "ricevuta", "targa": targa, "data": req.data.isoformat(),
          "kwh": req.kwh, "tipo_ricarica": req.tipo, "importo_eur": req.importo_eur, "operatore": req.operatore,
          "fonte": "ricevuta_conducente", "foto_sha": req.foto_sha,
          "corretto_a_mano": letta.get("kwh") is not None and abs(float(letta["kwh"]) - req.kwh) > 0.05,
          "ts": ora().isoformat()}
    with _lock:
        _aggiungi(os.path.join(_dir(fid), "eventi.jsonl"), [ev])
    return ev
