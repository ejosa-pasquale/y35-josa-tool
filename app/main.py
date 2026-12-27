"""
josa_api — API REST sopra josa_core.

Punto di ingresso: `uvicorn app.main:app --reload` in locale,
o il comando equivalente configurato per il deploy (vedi README_DEPLOY.md).

Serve anche il frontend (frontend/index.html) sulla route "/", cosi' backend
e frontend sono UN SOLO servizio da mettere online — niente Netlify separato,
niente indirizzo da copiare a mano tra i due.
"""

import json
import os

from fastapi import Depends, FastAPI, Header, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse

from . import auth, engine, schemas
from josa_core.utils import TASSO_SCONTO_DEFAULT
from josa_core import ipotesi as _ipotesi   # prezzi standard senza IVA

app = FastAPI(
    title="Y35 / JoSa Sizing Engine API",
    description="API per simulazione e dimensionamento infrastrutture di ricarica flotte aziendali.",
    version="0.1.0",
)

# In produzione, restringere allow_origins al dominio del frontend reale
# (es. https://tool.y35.eu) invece di "*".
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
    expose_headers=["Content-Disposition", "X-Riferimento"],
)


from app.lead import router as lead_router
from app.misura_reale import router as misura_router
from josa_core.lead import eventi as lead_eventi

app.include_router(lead_router)
app.include_router(misura_router)


@app.middleware("http")
async def segnali_uso_tool(request, call_next):
    """Registra quale funzione usa un'azienda (solo il dominio dell'email, mai la persona)."""
    risposta = await call_next(request)
    dominio = request.headers.get("x-y35-dominio", "")
    if dominio and request.method == "POST" and risposta.status_code < 400:
        try:
            lead_eventi.registra_percorso(dominio, request.url.path)
        except Exception:
            pass
    return risposta


import logging

log = logging.getLogger("y35")
for _avviso in auth.avviso_configurazione():
    log.warning("[CONFIG] %s", _avviso)

# Limiti delle richieste che arrivano all'API di Claude (protezione dei costi).
MAX_MESSAGGIO_CHAT = 8000
MAX_TURNI_CHAT = 60
MAX_CARATTERI_STORIA = 150_000
MAX_PROMPT_MATCHING = 30_000


def _errore_interno(contesto: str, e: Exception, status: int = 500) -> HTTPException:
    """Registra il dettaglio nei log del server e restituisce al client un messaggio
    senza traceback ne' risposte grezze di servizi esterni."""
    log.exception("[%s] %s", contesto, e)
    return HTTPException(status_code=status, detail=f"Errore interno in {contesto}. Riprova; se continua, contatta il supporto.")


FRONTEND_INDEX = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "frontend", "index.html")



@app.get("/version", include_in_schema=False)
def version():
    import os
    size = os.path.getsize(FRONTEND_INDEX) if os.path.isfile(FRONTEND_INDEX) else 0
    with open(FRONTEND_INDEX) as f:
        html = f.read()
    return {
        "frontend_size": size,
        "stage_report_count": html.count("stage-report"),
        "business_report_count": html.count("business-report"),
        "last_modified": os.path.getmtime(FRONTEND_INDEX)
    }

@app.get("/", include_in_schema=False)
def serve_frontend():
    if not os.path.isfile(FRONTEND_INDEX):
        raise HTTPException(status_code=404, detail="frontend/index.html non trovato accanto a questo servizio.")
    return FileResponse(
        FRONTEND_INDEX,
        headers={
            "Cache-Control": "no-cache, no-store, must-revalidate",
            "Pragma": "no-cache",
            "Expires": "0",
        }
    )


FRONTEND_DIAGNOSI = os.path.join(os.path.dirname(FRONTEND_INDEX), "diagnosi.html")


@app.get("/diagnosi", include_in_schema=False)
def serve_diagnosi():
    """Pagina della diagnosi energetica della ricarica (sede + flotta)."""
    if not os.path.isfile(FRONTEND_DIAGNOSI):
        raise HTTPException(status_code=404, detail="frontend/diagnosi.html non trovato.")
    return FileResponse(FRONTEND_DIAGNOSI, headers={"Cache-Control": "no-cache"})


FRONTEND_CONFRONTO = os.path.join(os.path.dirname(FRONTEND_INDEX), "confronto.html")


@app.get("/confronto", include_in_schema=False)
def serve_confronto():
    """Pagina del confronto costi Gasolio vs Elettrico e della misura del risparmio (IPMVP)."""
    if not os.path.isfile(FRONTEND_CONFRONTO):
        raise HTTPException(status_code=404, detail="frontend/confronto.html non trovato.")
    return FileResponse(FRONTEND_CONFRONTO, headers={"Cache-Control": "no-cache"})


FRONTEND_BENCHMARK = os.path.join(os.path.dirname(FRONTEND_INDEX), "benchmark.html")


@app.get("/benchmark", include_in_schema=False)
def serve_benchmark():
    """Pagina pubblica: su quante flotte reali e' verificato il dimensionamento Y35."""
    if not os.path.isfile(FRONTEND_BENCHMARK):
        raise HTTPException(status_code=404, detail="frontend/benchmark.html non trovato.")
    return FileResponse(FRONTEND_BENCHMARK, headers={"Cache-Control": "no-cache"})


@app.get("/api/v1/benchmark/flotte", tags=["meta"])
def benchmark_flotte():
    """Risultati salvati del benchmark di popolazione (dati pubblici, nessun nome)."""
    from josa_core.benchmark.flotte import risultati
    return risultati()


@app.get("/health", tags=["meta"])
def health():
    return {"status": "ok"}


@app.post("/api/v1/access/email", tags=["meta"])
async def accesso_email(req: dict, _=Depends(auth.limite_registrazione)):
    """Registra email e restituisce token valido 3 mesi. Notifica info@evfieldservice.it."""
    email = req.get("email", "").strip()
    fonte = req.get("fonte", "chat")
    risposta = await auth.registra_email(email, fonte)
    dominio = lead_eventi.dominio_da_email(risposta["email"])
    if dominio:
        lead_eventi.registra(dominio, "accesso")
    risposta["dominio"] = dominio
    return risposta


@app.post("/api/v1/access/verify", tags=["meta"])
def verify_access(body: dict, _=Depends(auth.limite_password)):
    """Verifica la password di accesso e rilascia un token temporaneo (30 giorni).

    Il gate è disattivato (tutte le password sono accettate) se la variabile
    d'ambiente ACCESS_PASSWORD non è impostata sul server — utile in sviluppo.
    La password interna (ACCESS_PASSWORD_INTERNA) rilascia un token "int" che
    mostra anche i costi di hardware e installazione.
    """
    password = str(body.get("password", ""))
    if auth.e_password_interna(password):
        return {"token": auth.genera_token("int"), "gate_attivo": auth.gate_attivo(), "interno": True}
    if not auth.verifica_password(password):
        raise HTTPException(status_code=401, detail="Password non corretta.")
    return {"token": auth.genera_token(), "gate_attivo": auth.gate_attivo(), "interno": False}


@app.post("/api/v1/simulate", response_model=schemas.SimulateResponse, tags=["engine"])
def simulate(req: schemas.SimulateRequest, _=Depends(auth.richiede_accesso_valido)):
    """Simula una configurazione hardware specifica sulla flotta data."""
    try:
        return engine.run_simulate(req)
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e))


@app.post("/api/v1/verifica-settimanale", tags=["engine"])
def weekly_check(req: schemas.WeeklyCheckRequest, _=Depends(auth.richiede_accesso_valido)):
    """Verifica la configurazione su settimane simulate, con tolleranza tra veicoli e sensitivita'."""
    try:
        return engine.run_weekly_check(req)
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e))


@app.post("/api/v1/optimize", response_model=schemas.OptimizeResponse, tags=["engine"])
def optimize(req: schemas.OptimizeRequest, _=Depends(auth.richiede_password)):
    """Esegue la beam search e ritorna le configurazioni ammissibili, ranked.
    E' il motore del wizard manuale: serve il token della password (o del team),
    il token dell'email non basta. La chat usa l'ottimizzatore lato server."""
    try:
        out = engine.run_optimize(req)
        if req.scelta_come_chat:
            from app.chat_analysis import scelta_colonnine_come_chat
            out = scelta_colonnine_come_chat(req, out)
        return out
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e))


@app.post("/api/v1/orchestrazione", tags=["engine"])
def orchestrazione(req: schemas.OrchestrazioneRequest, _=Depends(auth.richiede_accesso_valido)):
    """Orchestrazione energetica a 30 giorni sull'infrastruttura scelta: ricarica come oggi,
    ricarica intelligente sul prezzo al quarto d'ora (V1G) e V1G + V2G. Il dimensionamento
    non cambia."""
    from .orchestrazione import run_orchestrazione
    try:
        return run_orchestrazione(req)
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e))


@app.post("/api/v1/diagnosi", tags=["diagnosi"])
def diagnosi(req: schemas.DiagnosiRequest, _=Depends(auth.richiede_accesso_valido)):
    """Diagnosi energetica della ricarica: la flotta simulata dentro i consumi della sede
    (curva POD, bolletta o picco dichiarato), con finestre critiche, capacita' libera e costi."""
    from .diagnosi import run_diagnosi
    try:
        return run_diagnosi(req)
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e))


@app.post("/api/v1/diagnosi/curva-pod", tags=["diagnosi"])
def diagnosi_curva_pod(req: schemas.CurvaPodRequest, _=Depends(auth.richiede_accesso_valido)):
    """Legge il CSV quartorario del POD e restituisce la settimana tipo (media e 90o percentile)."""
    from josa_core.diagnosi import importa_curva_pod
    try:
        return importa_curva_pod(req.curva_csv, req.unita_curva)
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e))


@app.post("/api/v1/diagnosi/profilo-bolletta", tags=["diagnosi"])
def diagnosi_profilo_bolletta(req: schemas.ProfiloBollettaRequest, _=Depends(auth.richiede_accesso_valido)):
    """Ricostruisce il profilo settimanale della sede dai consumi per fascia di una bolletta (stima)."""
    from josa_core.diagnosi import profilo_da_fasce
    b = req.bolletta
    try:
        return {"settimana_kw": profilo_da_fasce(req.tipo_sede, b.kwh_f1, b.kwh_f2, b.kwh_f3, b.giorni),
                "affidabilita": "Stima da bolletta"}
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e))


@app.post("/api/v1/preventivo/leggi", tags=["preventivo"])
def preventivo_leggi(req: schemas.PreventivoPdfRequest, _=Depends(auth.richiede_accesso_valido),
                     x_access_token: str = Header(default="")):
    """Legge il PDF di un preventivo e ne estrae sedi, punti AC/DC, potenze e totale.
    I dati vanno rivisti dall'utente prima della verifica."""
    import base64, binascii
    from josa_core.preventivo import analizza_testo, estrai_testo_pdf
    try:
        if req.pdf_base64:
            try:
                dati = base64.b64decode(req.pdf_base64.split(",")[-1], validate=False)
            except (binascii.Error, ValueError):
                raise ValueError("Il file caricato non e' leggibile.")
            testo = estrai_testo_pdf(dati)
        elif req.testo:
            testo = req.testo
        else:
            raise ValueError("Carica il preventivo oppure incolla il suo testo.")
        out = analizza_testo(testo)
        if len(testo.strip()) < 50:
            out["avvisi"].append("Il file non contiene testo (forse e' una scansione): inserisci i dati a mano.")
        if not auth.token_interno(x_access_token):
            out["totale_imponibile_eur"] = None  # costi visibili solo al team interno
        return out
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e))


@app.post("/api/v1/preventivo/verifica", tags=["preventivo"])
def preventivo_verifica(req: schemas.VerificaPreventivoRequest, _=Depends(auth.richiede_accesso_valido),
                        x_access_token: str = Header(default="")):
    """Verifica un preventivo nei due sensi: quante auto regge e quale configurazione
    (punti e potenza) servirebbe per la flotta reale. I costi del preventivo entrano
    nella spiegazione solo per il team interno."""
    if not auth.token_interno(x_access_token):
        req = req.model_copy(update={"totale_imponibile_eur": None})
    try:
        return engine.run_verifica_preventivo(req)
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e))


def _valori_assunti(req: "schemas.ProgettoElettricoRequest") -> list[str]:
    """Dati di sito non forniti, che il tipico prende dai valori standard."""
    dati = req.model_fields_set
    out = []
    if "sistema" not in dati:
        out.append(f"sistema di distribuzione {req.sistema}")
    if "posa" not in dati and not any(z.posa for z in req.zone):
        out.append("posa delle linee in tubo interrato")
    if not req.zone and "lunghezza_dorsale_m" not in dati:
        out.append(f"dorsale dal quadro generale esistente lunga {req.lunghezza_dorsale_m:g} m")
    tutti = req.punti + [p for z in req.zone for p in z.punti]
    if any(p.lunghezza_m is None for p in tutti) and "lunghezza_linee_m" not in dati:
        out.append(f"distanza dei punti dal quadro di ricarica {req.lunghezza_linee_m:g} m")
    elif tutti and all(p.lunghezza_m for p in tutti) and req.fase == "tipico":
        out.append("distanze dei punti dal quadro di ricarica indicative (" +
                   ", ".join(sorted({f"{p.lunghezza_m:g}-{(p.lunghezza_max_m or p.lunghezza_m):g} m" for p in tutti})) + ")")
    if "ik_ka" not in dati:
        out.append(f"corrente di cortocircuito presunta {req.ik_ka:g} kA")
    if req.ra_ohm is None and req.sistema == "TT":
        out.append("resistenza di terra da misurare")
    if "k_correttivo" not in dati:
        out.append(f"coefficiente correttivo della portata K = {req.k_correttivo:g}")
    if req.potenza_disponibile_kw is None:
        out.append("potenza disponibile al POD da confermare")
    if "rdc_dd_integrato" not in dati:
        out.append("wallbox con rilevazione 6 mA DC integrata (differenziale tipo A)")
    return out


@app.post("/api/v1/progetto-elettrico/dimensiona", tags=["progetto-elettrico"])
def progetto_elettrico_dimensiona(req: schemas.ProgettoElettricoRequest, _=Depends(auth.richiede_accesso_valido)):
    """Dimensiona dorsale, quadro QG-EV e linee dei punti di ricarica (Ib, In, sezione, Iz, ΔV, PE,
    differenziali, SPD, DLM). Stessi calcoli del PDF, in JSON."""
    from josa_core.progetto_elettrico import dimensiona_impianto
    try:
        return dimensiona_impianto(req.model_dump())
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e))


@app.post("/api/v1/progetto-elettrico/pdf", tags=["progetto-elettrico"])
def progetto_elettrico_pdf(req: schemas.ProgettoElettricoRequest, _=Depends(auth.richiede_accesso_valido)):
    """Progetto elettrico in PDF: relazione tecnico-specialistica (A4) + schema unifilare (tav. E01, A3)."""
    from fastapi.responses import Response
    from josa_core.progetto_elettrico import genera_progetto_pdf
    try:
        solo = None if req.documento == "completo" else req.documento
        dati = req.model_dump()
        dati["_assunti"] = _valori_assunti(req)
        pdf, _d = genera_progetto_pdf(dati, solo=solo)
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e))
    nome = {"completo": "progetto-elettrico", "relazione": "relazione-tecnica", "unifilare": "schema-unifilare"}[req.documento]
    if req.fase == "tipico":
        nome = "tipico-" + nome
    return Response(content=pdf, media_type="application/pdf",
                    headers={"Content-Disposition": f'attachment; filename="{nome}.pdf"'})


# ----------------------------------------------------------------------------- confronto costi
@app.get("/api/v1/confronto-costi/prezzi", tags=["confronto-costi"])
def confronto_costi_prezzi():
    """Prezzi di riferimento (gasolio, energia in azienda) con fonte, data e flag IVA.
    Stanno in un file dati (josa_core/confronto_costi/prezzi_riferimento.json), non nel codice."""
    from . import confronto_costi
    return confronto_costi.prezzi_riferimento()


@app.get("/api/v1/ipotesi", tags=["meta"])
def ipotesi_y35():
    """Tabella unica delle ipotesi standard Y35 (consumi, prezzi, km, giorni, costi) con fonte e data."""
    from josa_core import ipotesi, prezzo_standard
    try:
        agg = dict(prezzo_standard.stato(), avviso=prezzo_standard.avviso())
    except (OSError, ValueError, KeyError) as e:
        agg = {"avviso": f"Prezzo standard dell'energia non calcolabile: {e}"}
    return {"voci": ipotesi.tabella(), "prezzo_energia_aggiornamento": agg}


@app.post("/api/v1/confronto-costi/calcola", tags=["confronto-costi"])
def confronto_costi_calcola(req: schemas.ConfrontoCostiRequest, _=Depends(auth.richiede_accesso_valido)):
    """Costo energetico per 100 km diesel ed elettrico, prezzo di pareggio, risparmio per veicolo e
    per flotta in base al mix di ricarica (azienda, casa, pubblico AC, pubblico DC), sensitivita'
    e CO2 evitata (modulo carbon). Un mix che non somma a 100% da' errore 422; un canale senza
    prezzo non si calcola e compare in 'segnalazioni'."""
    from . import confronto_costi
    try:
        return confronto_costi.calcola(req)
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e))


@app.post("/api/v1/confronto-costi/ipmvp/piano", tags=["confronto-costi"])
def confronto_costi_piano(req: schemas.PianoMVRequest, _=Depends(auth.richiede_accesso_valido)):
    """Piano di misura e verifica IPMVP opzione B: confine, periodi, variabili indipendenti,
    fonti dei dati, formule, aggiustamenti, responsabilita'."""
    from . import confronto_costi
    try:
        return confronto_costi.piano(req)
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e))


@app.post("/api/v1/confronto-costi/ipmvp/base-di-partenza", tags=["confronto-costi"])
def confronto_costi_base(req: schemas.BasePartenzaRequest, _=Depends(auth.richiede_accesso_valido)):
    """Base di partenza dai 12 mesi di fuel card e km: l/100 km ed EUR/km per veicolo e di flotta.
    Restituisce il file della base bloccata (impronta SHA-256 + firma del server) da allegare al contratto."""
    from . import confronto_costi
    try:
        return confronto_costi.base(req)
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e))


@app.post("/api/v1/confronto-costi/ipmvp/verifica", tags=["confronto-costi"])
def confronto_costi_verifica(req: schemas.VerificaRisparmioRequest, _=Depends(auth.richiede_accesso_valido)):
    """Risparmio misurato e verificato secondo il protocollo IPMVP: controlla la base firmata,
    riporta il costo di partenza alle condizioni del periodo di misura (km e indice del gasolio),
    applica gli aggiustamenti straordinari motivati, sottrae il costo misurato per canale e
    calcola l'eventuale success fee. I kWh in azienda si leggono con /api/v1/carbon/sessions/import
    (export sessioni di qualsiasi gestore o letture MID)."""
    from . import confronto_costi
    try:
        return confronto_costi.verifica(req)
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e))


@app.post("/api/v1/confronto-costi/report-pdf", tags=["confronto-costi"])
def confronto_costi_report(req: schemas.ReportConfrontoRequest, _=Depends(auth.richiede_accesso_valido)):
    """Report PDF con il brand Y35: ipotesi, fonti con date, risultati, sensitivita', CO2 e,
    se forniti, piano di misura e verifica, base di partenza e risparmio verificato."""
    from fastapi.responses import Response
    from . import confronto_costi
    try:
        pdf = confronto_costi.report_pdf(req)
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e))
    return Response(content=pdf, media_type="application/pdf",
                    headers={"Content-Disposition": 'attachment; filename="confronto-gasolio-elettrico.pdf"'})


@app.post("/api/v1/scenarios/compare", response_model=schemas.ScenarioCompareResponse, tags=["engine"])
def scenarios_compare(req: schemas.ScenarioCompareRequest, _=Depends(auth.richiede_accesso_valido)):
    """Confronta TUTTI gli scenari ammissibili trovati (non solo il migliore),
    più i benchmark standard 1:1/1:2/1:4 auto/punto — per ciascuno: KPI operativi,
    impatto TCO/ROI/NPV/payback, e piano di ricarica giornaliero (timeline di potenza).
    """
    try:
        return engine.run_scenario_compare(req)
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e))


@app.post("/api/v1/site-scoring", response_model=schemas.SiteScoringResponse, tags=["site-scoring"])
def site_scoring(req: schemas.SiteScoringRequest, _=Depends(auth.richiede_accesso_valido)):
    """Valuta la qualità di un sito per infrastruttura di ricarica su quattro
    criteri (traffico, accessibilità, demografia, servizi nell'area), grado A-F.

    Metodologia propria — non conformità letterale a una norma specifica. Vedi
    il campo 'metodologia' nella risposta per il dettaglio.
    """
    try:
        return engine.run_site_scoring(req)
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e))


@app.post("/api/v1/site-scoring/parcheggi", tags=["site-scoring"])
def site_parcheggi(req: schemas.ParcheggiOsmRequest, _=Depends(auth.richiede_accesso_valido)):
    """Parcheggi intorno alla sede da OpenStreetMap, classificati (aziendale,
    probabile, da confermare, pubblico, incerto) con i posti stimati.
    Solo dati vettoriali OSM, nessuna analisi di immagini."""
    from dataclasses import asdict
    from josa_core.parcheggi_osm import cerca_parcheggi
    if not (req.indirizzo and req.indirizzo.strip()) and (req.lat is None or req.lon is None):
        raise HTTPException(status_code=422, detail="Inserisci l'indirizzo della sede.")
    try:
        ris = cerca_parcheggi(indirizzo=req.indirizzo, lat=req.lat, lon=req.lon,
                              raggio_m=req.raggio_m, azienda=req.azienda)
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e))
    except Exception:
        raise HTTPException(status_code=502, detail="OpenStreetMap non risponde in questo momento. Riprova tra poco o inserisci i posti a mano.")
    out = dict(ris)
    out["parcheggi"] = [{k: v for k, v in asdict(p).items() if k != "tags"} for p in ris["parcheggi"]]
    return out


@app.post("/api/v1/compliance/dm2025", response_model=schemas.ComplianceDM2025Response, tags=["compliance"])
def compliance_dm2025(req: schemas.ComplianceDM2025Request, _=Depends(auth.richiede_accesso_valido)):
    """Verifica obblighi minimi DM 28/10/2025 per un parcheggio aziendale.

    ATTENZIONE: risultato best-effort basato su fonti secondarie, non un parere
    legale — vedi il campo 'disclaimer' e 'fonti_da_verificare' nella risposta.
    """
    try:
        return engine.run_compliance_check(req)
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e))


@app.post("/api/v1/v2g/dispatch", response_model=schemas.V2GDispatchResponse, tags=["v2g"])
def v2g_dispatch(req: schemas.V2GDispatchRequest, _=Depends(auth.richiede_accesso_valido)):
    """Risolve un singolo passo di dispacciamento V2G: ogni veicolo trattato come
    asset energetico ('batteria distribuita'), con vincolo hard di mobilità
    (SoC minimo all'orario di partenza), peak shaving, prezzi dinamici, FV,
    costo di degrado batteria. Vedi josa_core.ems.dispatch per i dettagli.
    """
    try:
        return engine.run_v2g_dispatch(req)
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e))


@app.post("/api/v1/v2g/weekly-dispatch", response_model=schemas.V2GWeeklyDispatchResponse, tags=["v2g"])
def v2g_weekly_dispatch(req: schemas.V2GWeeklyDispatchRequest, _=Depends(auth.richiede_accesso_valido)):
    """Dispacciamento V2G su un orizzonte multi-giorno (tipicamente una settimana
    lavorativa, 168 ore), con MPC a orizzonte scorrevole — mostra come il motore
    decide quando caricare, sospendere, scaricare in V2G o preservare la batteria
    di ogni veicolo lungo l'intera settimana, in funzione dei turni (partenze).
    """
    try:
        return engine.run_v2g_weekly_dispatch(req)
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e))


# ============== CARBON ACCOUNTING ==============
# Metodologia allineata alla ISO 14064-2, verificabile da terza parte.

@app.get("/api/v1/carbon/factors", tags=["carbon"])
def carbon_factors(_=Depends(auth.richiede_accesso_valido)):
    """Libreria dei fattori di emissione con fonte, anno, stato e versione,
    piu' versione di metodologia e dicitura da usare in UI e report."""
    from josa_core import carbon
    lib = carbon.load_default_library()
    return {
        "versione_libreria": lib.versione,
        "versione_metodologia": carbon.METODOLOGIA_VERSIONE,
        "dicitura": carbon.DICITURA_METODOLOGIA,
        "fattori": lib.all(),
        "default_elettricita": lib.electricity_location()["id"],
    }


@app.post("/api/v1/carbon/quantify", tags=["carbon"])
def carbon_quantify(req: schemas.CarbonQuantifyRequest, _=Depends(auth.richiede_accesso_valido)):
    """Quantificazione ex-ante: simula la configurazione scelta e calcola
    baseline, progetto e riduzione netta (tCO2e/anno), con breakdown, confine
    di progetto (SSR), fattori usati e valore economico opzionale."""
    try:
        return engine.run_carbon_quantify(req)
    except (ValueError, KeyError) as e:
        raise HTTPException(status_code=422, detail=str(e))


@app.post("/api/v1/carbon/quick", tags=["carbon"])
def carbon_quick(req: schemas.CarbonQuickRequest, _=Depends(auth.richiede_accesso_valido)):
    """Stima rapida dalla home: n. veicoli, km/anno, % elettrificazione, % ricarica aziendale."""
    try:
        return engine.run_carbon_quick(req)
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e))


@app.post("/api/v1/carbon/ex-post", tags=["carbon"])
def carbon_ex_post(req: schemas.CarbonExPostRequest, _=Depends(auth.richiede_accesso_valido)):
    """Quantificazione ex-post dai dati monitorati (kWh per fonte, km per gruppo,
    litri PHEV): un risultato per periodo, il totale e i controlli di qualita'."""
    try:
        return engine.run_carbon_ex_post(req)
    except (ValueError, KeyError) as e:
        raise HTTPException(status_code=422, detail=str(e))


@app.post("/api/v1/carbon/sessions/import", tags=["carbon"])
def carbon_sessions_import(req: schemas.CarbonSessionsImportRequest, _=Depends(auth.richiede_accesso_valido)):
    """Legge l'export sessioni di un CPMS (transazioni OCPP: startTimestamp,
    meterStart/meterStop in Wh, oppure una colonna energia) e restituisce i kWh
    di deposito per mese e per colonnina, da usare nei periodi ex-post."""
    try:
        return engine.run_carbon_sessions_import(req)
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e))


@app.post("/api/v1/carbon/evidence-pack", tags=["carbon"])
def carbon_evidence_pack(req: schemas.CarbonEvidenceRequest, _=Depends(auth.richiede_accesso_valido)):
    """Pacchetto evidenze per il verificatore: input, ipotesi, fattori con fonte,
    risultato, breakdown CSV e hash SHA-256 di input e risultato."""
    try:
        return engine.run_carbon_evidence(req, app.version)
    except (ValueError, KeyError) as e:
        raise HTTPException(status_code=422, detail=str(e))


@app.post("/api/v1/carbon/baseline/import", tags=["carbon"])
def carbon_baseline_import(req: schemas.CarbonBaselineImportRequest, _=Depends(auth.richiede_accesso_valido)):
    """Baseline ex-post da dati storici misurati: legge l'export fuel card dei 12 mesi prima del
    progetto (targa o gruppo, data, litri, km o odometro) e restituisce per gruppo i km/L misurati,
    i rifornimenti, il periodo coperto e i controlli QA/QC. Il campo per_gruppo va passato come
    baseline_storica a /api/v1/carbon/ex-post."""
    try:
        return engine.run_carbon_baseline_import(req)
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e))


def _documento_carbon(req, costruisci, nome_file: str, x_access_token: str):
    from fastapi.responses import Response
    from josa_core.report_cliente import genera_docx, genera_pdf

    if not auth.token_interno(x_access_token):
        raise HTTPException(status_code=403, detail="I documenti carbon per il cliente si emettono solo con l'Accesso team Y35.")
    try:
        doc = costruisci(req, app.version)
        dati = genera_pdf(doc) if req.formato == "pdf" else genera_docx(doc)
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e))
    except Exception as e:
        raise _errore_interno("documento carbon", e)
    mime = "application/pdf" if req.formato == "pdf" else \
        "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
    return Response(content=dati, media_type=mime, headers={
        "Content-Disposition": f'attachment; filename="{nome_file}.{req.formato}"',
        "X-Riferimento": doc.meta["riferimento"]})


@app.post("/api/v1/carbon/project-plan", tags=["carbon"])
def carbon_project_plan(req: schemas.CarbonProjectPlanRequest, x_access_token: str = Header(default="")):
    """Piano di progetto GHG (PDF o Word, stile report cliente Y35): descrizione, proponente e ruoli,
    confine SSR, baseline e alternative, quantificazione, monitoraggio, qualita' dei dati e registri,
    incertezza, versioni. Solo con l'Accesso team Y35."""
    from app.carbon_documenti import piano_di_progetto
    return _documento_carbon(req, piano_di_progetto, "Y35-Piano-di-progetto-GHG", x_access_token)


@app.post("/api/v1/carbon/relazione-asseverata", tags=["carbon"])
def carbon_relazione_asseverata(req: schemas.CarbonRelazioneRequest, x_access_token: str = Header(default="")):
    """Relazione tecnica asseverata dell'ex-post (PDF o Word): dati del tecnico e del suo ruolo,
    perimetro, periodo, risultati, incertezza, fonti dati, hash del pacchetto evidenze, spazio per
    firma e timbro. Solo con l'Accesso team Y35."""
    from app.carbon_documenti import relazione_asseverata
    return _documento_carbon(req, relazione_asseverata, "Y35-Relazione-tecnica-asseverata", x_access_token)


@app.post("/api/v1/tco/powertrain", tags=["tco"])
def tco_powertrain(req: schemas.TCOPowertrainRequest, _=Depends(auth.richiede_accesso_valido)):
    """TCO mensile per modello: canone + energia/carburante per ICE, PHEV e BEV, con il
    prezzo dell'energia ricavato dalla readiness domestica e le soglie di km di pareggio."""
    import dataclasses
    from josa_core.tco_powertrain import ModelloVeicolo, prezzo_energia_da_readiness, tco_mensile_modello
    prezzo = prezzo_energia_da_readiness(
        req.readiness_domestica_pct, req.prezzo_domestico_eur_kwh, req.prezzo_aziendale_eur_kwh,
        req.prezzo_pubblico_eur_kwh, req.copertura_aziendale_pct)
    return {
        "prezzo_energia_eur_kwh": round(prezzo, 4),
        "modelli": [dataclasses.asdict(tco_mensile_modello(
            ModelloVeicolo(**m.model_dump()), req.km_anno, req.prezzo_carburante_eur_l, prezzo,
            req.quota_elettrica_phev_pct / 100.0)) for m in req.modelli],
    }


@app.post("/api/v1/tco/business-case", tags=["tco"])
def tco_business_case(req: schemas.BusinessCaseRequest, _=Depends(auth.richiede_accesso_valido)):
    """Cash flow, payback in mesi e VAN dell'infrastruttura con rampa di adozione."""
    import dataclasses
    from josa_core.tco_powertrain import business_case_infrastruttura
    return dataclasses.asdict(business_case_infrastruttura(
        req.capex_per_anno_eur, req.risparmio_a_regime_eur, req.anni, tuple(req.rampa_adozione),
        req.tasso_sconto_pct / 100.0, req.capex_a_t0))


@app.post("/api/v1/tco/hybrid-roi", tags=["tco"])
def hybrid_roi(req: dict, _=Depends(auth.richiede_accesso_valido)):
    """ROI a tre colonne per flotte ibride plug-in: Diesel puro / Ibrido / EV puro.

    Parametri attesi nel body JSON:
    - n_veicoli, km_giornalieri_per_veicolo, autonomia_elettrica_km
    - consumo_elettrico_kwh_km, consumo_benzina_l100km (ibrido oltre autonomia)
    - consumo_benzina_diesel_l100km (diesel puro di confronto)
    - prezzo_benzina_eur_l, prezzo_energia_kwh
    - infra_capex_eur, orizzonte_anni
    - probabilita_ricarica (0-1, opzionale)
    """
    from josa_core.tco import compute_hybrid_roi
    import dataclasses
    try:
        result = compute_hybrid_roi(
            n_veicoli=int(req.get("n_veicoli", 1)),
            km_giornalieri_per_veicolo=float(req.get("km_giornalieri_per_veicolo", 50)),
            autonomia_elettrica_km=float(req.get("autonomia_elettrica_km", 50)),
            consumo_elettrico_kwh_km=float(req.get("consumo_elettrico_kwh_km", 0.18)),
            consumo_benzina_l100km=float(req.get("consumo_benzina_l100km", 6.0)),
            consumo_benzina_diesel_l100km=float(req.get("consumo_benzina_diesel_l100km", 8.0)),
            prezzo_benzina_eur_l=float(req.get("prezzo_benzina_eur_l", _ipotesi.valore("prezzo_benzina_eur_l", 1.529))),
            prezzo_energia_kwh=float(req.get("prezzo_energia_kwh", _ipotesi.valore("prezzo_energia_aziendale_eur_kwh", 0.26))),
            infra_capex_eur=float(req.get("infra_capex_eur", 5000.0)),
            infra_om_annuo_eur=float(req.get("infra_om_annuo_eur", 200.0)),
            orizzonte_anni=int(req.get("orizzonte_anni", 10)),
            probabilita_ricarica=req.get("probabilita_ricarica"),
        )
        return dataclasses.asdict(result)
    except (ValueError, TypeError, KeyError) as e:
        raise HTTPException(status_code=422, detail=str(e))


@app.post("/api/v1/sensitivity", tags=["analisi"])
def sensitivity_analysis(req: dict, _=Depends(auth.richiede_accesso_valido)):
    """Matrice di sensitivity: per ogni configurazione hardware ragionevole,
    mostra cambi/colonnina, attesa, copertura, picco e zona operativa.
    Include confronto AC vs AC+DC per mostrare l'impatto della ricarica rapida.
    """
    import dataclasses
    from josa_core.sensitivity import calcola_sensitivity
    from app import schemas, engine as eng

    try:
        # Ricostruisce request simulate dal body
        gruppi_raw = req.get("gruppi", [])
        catalogo_raw = req.get("catalogo_hardware", [])
        policy_raw = req.get("policy", {})

        gruppi = [schemas.FleetGroup(**g) for g in gruppi_raw]
        catalogo = [schemas.HardwareSpec(**h) for h in catalogo_raw]
        policy = schemas.EnginePolicy(**policy_raw)

        budget_max = float(req.get("budget_max_eur", 999999.0))
        soglia_cambi = int(req.get("soglia_cambi_per_colonnina", 4))
        fattori = req.get("fattori_settimanali", [1.0, 1.0, 1.0, 1.0, 0.8])

        # Stima parametri flotta dal primo gruppo
        g0 = gruppi[0]
        n_veicoli = int(g0.n_veicoli)
        km_giornalieri = float(g0.km_per_giro) * float(g0.giri_per_veicolo_giorno)
        consumo = float(g0.consumo_kwh_km)
        p_max_ac = float(g0.potenza_max_ricarica_ac_kw)
        h_start = g0.finestra_inizio.hour + g0.finestra_inizio.minute / 60.0
        h_end = g0.finestra_fine.hour + g0.finestra_fine.minute / 60.0
        finestra_h = max(1.0, h_end - h_start)

        catalogo_dicts = [
            {"nome": h.nome, "potenza_kw": h.potenza_kw,
             "costo_acq": h.costo_acquisto_eur, "costo_ins": h.costo_installazione_eur}
            for h in catalogo
        ]

        def sim_fn(cfg: dict):
            sim_req = schemas.SimulateRequest(
                gruppi=gruppi,
                catalogo_hardware=catalogo,
                configurazione=schemas.HardwareConfig(quantita=cfg),
                policy=policy,
            )
            return eng.run_simulate(sim_req)

        rows = calcola_sensitivity(
            sim_fn=sim_fn,
            catalogo=catalogo_dicts,
            n_veicoli=n_veicoli,
            km_giornalieri=km_giornalieri,
            consumo_kwh_km=consumo,
            p_max_ac_kw=p_max_ac,
            finestra_h=finestra_h,
            p_shave_kw=policy.p_shaving_kw,
            soglia_cambi=soglia_cambi,
            budget_max=budget_max,
            fattori_settimanali=fattori,
        )

        return {
            "righe": [dataclasses.asdict(r) for r in rows],
            "soglia_cambi": soglia_cambi,
            "n_verde": sum(1 for r in rows if r.zona == "verde"),
            "raccomandazione_principale": rows[0].raccomandazione if rows else "Nessuna configurazione trovata",
        }
    except Exception as e:
        raise HTTPException(status_code=422, detail=str(e))


@app.post("/api/v1/costo-infrastruttura", tags=["analisi"])
def costo_infrastruttura(req: dict, _=Depends(auth.richiede_accesso_valido)):
    """Computo della linea elettrica di sede (dorsale, quadri, cavi, lavoro, scavi; colonnine escluse)
    per una configurazione: stesso calcolo del business case della chat e del report cliente."""
    from josa_core.costo_infrastruttura import costo_infrastruttura_da_config
    try:
        cfg = {str(k): int(v) for k, v in (req.get("config") or {}).items() if int(v or 0) > 0}
        if not cfg:
            raise ValueError("Configurazione vuota.")
        lung = req.get("lunghezza_dorsale_m")
        lung = float(lung) if lung not in (None, "") else None
        if lung is not None and not 1 <= lung <= 1000:
            raise ValueError("Lunghezza della dorsale tra 1 e 1000 m.")
        # stessa regola della chat: quota budgettaria sotto 5 colonnine, passaggio graduale fino a 8,
        # computo voce per voce con distanza o scavo indicati
        from app.chat_analysis import _infrastruttura
        from josa_core.chat_engine import _sino
        out = _infrastruttura(cfg, cfg, {"catalogo_hardware": req.get("catalogo_hardware") or [],
                                         "policy": req.get("policy") or {}, "lunghezza_dorsale_m": lung,
                                         "tipo_scavo": req.get("tipo_scavo"), "quadro_capiente": _sino(req.get("quadro_capiente"))})
        if not out.get("totale_eur") and out.get("ipotesi"):
            raise ValueError(out.get("metodo") or "Linea non stimata.")
        return out
    except (ValueError, TypeError) as e:
        raise HTTPException(status_code=422, detail=str(e))


@app.post("/api/v1/business-report", tags=["analisi"])
def business_report(req: dict, _=Depends(auth.richiede_accesso_valido)):
    """Business Report completo — tutti i KPI del Business Advisor Streamlit:
    decisione GO/REVIEW, snapshot, finanziario completo, TCO grafico km,
    ESG, confronto soluzioni, Gantt per stazione.
    """
    from josa_core.business_report import compute_business_report
    from app import schemas, engine as eng
    try:
        gruppi = [schemas.FleetGroup(**g) for g in req.get("gruppi", [])]
        catalogo = [schemas.HardwareSpec(**h) for h in req.get("catalogo_hardware", [])]
        policy = schemas.EnginePolicy(**req.get("policy", {}))
        config = req.get("config", {})
        soluzioni = req.get("soluzioni", [])
        budget_max = float(req.get("budget_max_eur", 30000.0))
        tco_params = req.get("tco_params", {})

        # Simula configurazione selezionata (base + stress)
        # Fuel e ipotesi carbon coerenti con il report: la riduzione CO2 (KPI 'co2')
        # usa lo stesso consumo diesel di baseline del TCO del report.
        _fd = schemas.FuelCostsIn()   # default dalla tabella ipotesi (consumo reale OBFCM, prezzo MIMIT)
        fuel_br = schemas.FuelCostsIn(diesel_km_l=float(tco_params.get("km_l") or _fd.diesel_km_l),
                                      diesel_eur_l=float(tco_params.get("e_l") or _fd.diesel_eur_l))
        carbon_br = schemas.CarbonAssumptionsIn(**(req.get("carbon") or {}))
        sim_req = schemas.SimulateRequest(
            gruppi=gruppi, catalogo_hardware=catalogo,
            configurazione=schemas.HardwareConfig(quantita=config), policy=policy,
            fuel=fuel_br, carbon=carbon_br)
        res_base = eng.run_simulate(sim_req)

        # Stress: consumi +20% e arrivi 15 minuti in ritardo. Prima i parametri finivano
        # nella policy (campi inesistenti, ignorati) e lo stress era uguale alla base.
        try:
            res_stress = eng.run_simulate(schemas.SimulateRequest(
                gruppi=gruppi, catalogo_hardware=catalogo,
                configurazione=schemas.HardwareConfig(quantita=config), policy=policy,
                fuel=fuel_br, carbon=carbon_br,
                stress_test=True, stress_extra_consumo_pct=20.0, stress_ritardo_min=15.0))
        except Exception:
            res_stress = res_base

        # Parametri flotta
        fleet_nv = sum(g.n_veicoli for g in gruppi)
        fleet_km_day = sum(g.km_per_giro * g.giri_per_veicolo_giorno * g.n_veicoli for g in gruppi)
        fleet_cons = sum(g.consumo_kwh_km * g.km_per_giro * g.giri_per_veicolo_giorno * g.n_veicoli
                         for g in gruppi) / max(fleet_km_day, 1)

        # Estrai sessioni da gantt_veicoli (formato reale del response)
        gantt_raw = []
        for v in res_base.get("gantt_veicoli", []):
            for s in v.get("segmenti", []):
                if s.get("stato") == "carica_azienda" and s.get("colonnina"):
                    gantt_raw.append({
                        "log_p": {"st": s.get("colonnina"), "i": s.get("inizio"), "ec": s.get("fine")},
                        "vid": v.get("vehicle_id", "EV"),
                        "caricato": s.get("energia_kwh", 0.0),
                    })

        # Percorso guidato: il CAPEX del report comprende anche la linea elettrica di sede (stesso
        # computo della chat); dalla chat i KPI arrivano gia' calibrati (analisi_calibrata).
        infra_eur = 0.0
        if not isinstance(req.get("analisi_calibrata"), dict) and config:
            from josa_core.costo_infrastruttura import costo_infrastruttura_da_config
            try:
                infra_eur = costo_infrastruttura_da_config(
                    {k: int(v) for k, v in config.items() if v}, req.get("catalogo_hardware", []),
                    req.get("policy", {}))["totale_eur"]
            except (ValueError, TypeError):
                infra_eur = 0.0
        kpi_base = dict(res_base.get("kpi", {}))
        kpi_base["c_cap"] = float(kpi_base.get("c_cap", 0.0)) + infra_eur
        report = compute_business_report(
            kpi=kpi_base,
            kpi_stress=res_stress.get("kpi", {}),
            config=config,
            timeline_p=res_base.get("timeline_p_kw", []),
            sessions=gantt_raw,
            soluzioni=soluzioni,
            fleet_nv=fleet_nv,
            fleet_km_day_total=fleet_km_day,
            fleet_cons_avg=fleet_cons,
            budget_max=budget_max,
            p_shaving=float(policy.p_shaving_kw),
            c_pri_medio=float(tco_params.get("c_pri_medio", _ipotesi.valore("prezzo_energia_aziendale_eur_kwh", 0.26))),
            c_pub=float(tco_params.get("c_pub", _ipotesi.valore("prezzo_energia_pubblica_eur_kwh", 0.566))),
            km_l=fuel_br.diesel_km_l,
            e_l=fuel_br.diesel_eur_l,
            c_mnt_die=float(tco_params.get("c_mnt_die", 0.0)),
            c_mnt_ev=float(tco_params.get("c_mnt_ev", 0.0)),
            c_acq_die=float(tco_params.get("c_acq_die", 25000.0)),
            c_acq_ev=float(tco_params.get("c_acq_ev", 35000.0)),
            tco_period=int(tco_params.get("tco_period", 36)),
            fin_horizon_years=int(tco_params.get("fin_horizon_years", 10)),
            fin_discount_rate=float(tco_params.get("fin_discount_rate", TASSO_SCONTO_DEFAULT)),
        )
        _carbon_res = eng._carbon_from_kpi(res_base.get("kpi", {}), gruppi, fuel_br, carbon_br, res_base.get("timeline_p_kw"))
        report["carbon"] = eng._carbon_summary(_carbon_res)
        report["carbon"]["valore_economico"] = _carbon_res["valore_economico"]
        if infra_eur:
            report["infrastruttura_eur"] = round(infra_eur, 2)
            report["capex_totale_eur"] = float(report.get("capex_totale_eur") or 0.0)
        if isinstance(req.get("analisi_calibrata"), dict):
            from josa_core.business_report import allinea_analisi_calibrata
            report = allinea_analisi_calibrata(report, req["analisi_calibrata"])
        return report
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e))
    except Exception as e:
        raise _errore_interno("business report", e)


@app.post("/api/v1/vehicle-matching", tags=["analisi"])
async def vehicle_matching(req: dict, _=Depends(auth.richiede_accesso_valido), __=Depends(auth.limite_claude)):
    """Vehicle Matching — chiama Claude API lato server per evitare CORS.
    Riceve la lista di veicoli e restituisce le alternative EV con scoring.
    """
    import os, re, httpx
    
    api_key = os.environ.get("ANTHROPIC_API_KEY", "")
    if not api_key:
        raise HTTPException(status_code=500, detail="ANTHROPIC_API_KEY non configurata sul server.")
    
    prompt = req.get("prompt", "")
    if not prompt or not isinstance(prompt, str):
        raise HTTPException(status_code=422, detail="Campo 'prompt' mancante.")
    if len(prompt) > MAX_PROMPT_MATCHING:
        raise HTTPException(status_code=413, detail="Elenco veicoli troppo lungo: dividilo in piu' richieste.")
    
    try:
        import json
        async with httpx.AsyncClient(timeout=90.0) as client:
            r = await client.post(
                "https://api.anthropic.com/v1/messages",
                headers={
                    "x-api-key": api_key,
                    "anthropic-version": "2023-06-01",
                    "content-type": "application/json",
                },
                json={
                    "model": "claude-sonnet-4-6",
                    "max_tokens": 6000,
                    "messages": [{"role": "user", "content": prompt}]
                }
            )
        if r.status_code != 200:
            log.error("[vehicle-matching] Claude API %s: %s", r.status_code, r.text[:300])
            raise HTTPException(status_code=502, detail="Il servizio di analisi non ha risposto correttamente. Riprova tra poco.")
        data = r.json()
        if "error" in data:
            log.error("[vehicle-matching] Claude API: %s", data["error"])
            raise HTTPException(status_code=502, detail="Il servizio di analisi non ha risposto correttamente. Riprova tra poco.")
        text = data.get("content", [{}])[0].get("text", "")
        if not text:
            raise HTTPException(status_code=500, detail=f"Claude API risposta vuota.")
        clean = text.replace("```json", "").replace("```", "").strip()
        # Gestisci JSON troncato: tenta parse, se fallisce cerca il punto di troncamento
        try:
            return json.loads(clean)
        except json.JSONDecodeError:
            # Trova l'ultimo oggetto completo nell'array "veicoli"
            try:
                # Cerca di chiudere il JSON troncato
                last_complete = clean.rfind('},\n    {')
                if last_complete == -1:
                    last_complete = clean.rfind('}]')
                if last_complete > 0:
                    # Tenta di completare il JSON fino all'ultimo veicolo completo
                    partial = clean[:last_complete+1]
                    # Chiudi veicoli[], scenari{}, etc.
                    partial += '],"scenari":{},"incentivi":{},"raccomandazione":"Analisi parziale - risposta troncata"}'
                    return json.loads(partial)
            except Exception:
                pass
            log.error("[vehicle-matching] JSON non leggibile: %s", clean[:200])
            raise HTTPException(status_code=502, detail="Risposta troppo lunga o incompleta: riprova con meno veicoli.")
    except HTTPException:
        raise
    except json.JSONDecodeError as e:
        raise _errore_interno("vehicle matching", e, 502)
    except Exception as e:
        raise _errore_interno("vehicle matching", e, 502)


# ============== STUDIO SALVATO E PREVISTO VS REALE ==============

def _studio_errore(e: ValueError):
    return HTTPException(status_code=422, detail=str(e))


@app.post("/api/v1/studio/salva", tags=["studio"])
def studio_salva(req: dict, _=Depends(auth.richiede_accesso_valido)):
    """Salva lo studio come file firmato (nessun database): il server estrae il piano per
    sede dai risultati (punti, energia, sessioni, picco, CO2), aggiunge l'impronta SHA-256
    e la firma HMAC. Il file si riapre con /api/v1/studio/apri ed e' il piano bloccato
    per il controllo previsto vs reale."""
    from josa_core import studio
    dati = req.get("dati") or {}
    if len(json.dumps(dati, default=str)) > studio.MAX_FILE_BYTES:
        raise HTTPException(status_code=413, detail="Studio troppo grande per essere salvato.")
    try:
        return studio.salva(req.get("titolo") or "", req.get("analisi"), dati)
    except ValueError as e:
        raise _studio_errore(e)


@app.post("/api/v1/studio/apri", tags=["studio"])
def studio_apri(req: dict, _=Depends(auth.richiede_accesso_valido)):
    """Riapre uno studio salvato: controlla impronta e firma e restituisce piano e dati.
    Il file va passato come testo (campo 'file'), cosi' com'e' stato scaricato."""
    from josa_core import studio
    try:
        return studio.apri(req.get("file"))
    except ValueError as e:
        raise _studio_errore(e)


@app.post("/api/v1/studio/previsto-reale", tags=["studio"])
def studio_previsto_reale(req: dict, _=Depends(auth.richiede_accesso_valido)):
    """Previsto vs reale: lo studio salvato contro i dati reali, da una fonte o da entrambe.
    'csv': export sessioni delle colonnine (CPMS/OCPP): sessioni, punti, rotazione, energia.
    'curva' + 'tipo_curva': curva a 15 minuti del contatore, 'dedicato' (linea colonnine:
    energia e picco misurati) o 'pod' (contatore generale: picco della sede contro
    'contratto_kw'; con 'csv_prima' anche l'energia delle auto stimata).
    Per sede: energia, sessioni per punto, picco, energia annua, CO2 e risparmio (stime
    proporzionali al piano), controllo incrociato tra le fonti ed esito del dimensionamento."""
    from josa_core import studio
    try:
        return studio.previsto_vs_reale_unito(
            req.get("file"), req.get("csv"), req.get("curva"), req.get("tipo_curva") or "dedicato",
            req.get("csv_prima"), req.get("contratto_kw"), req.get("sede") or None,
            req.get("tolleranza_pct") or studio.TOLLERANZA_DEFAULT_PCT,
            req.get("n_veicoli_reali") or None, req.get("colonnine_per_sede") or None)
    except ValueError as e:
        raise _studio_errore(e)


@app.post("/api/v1/studio/previsto-reale-contatore", tags=["studio"])
def studio_previsto_reale_contatore(req: dict, _=Depends(auth.richiede_accesso_valido)):
    """Previsto vs reale dalla curva a 15 minuti di un contatore. tipo 'dedicato': contatore
    MID sulla linea delle colonnine (energia e picco della ricarica misurati). tipo 'pod':
    contatore generale; il picco della sede si confronta con il contratto, l'energia delle
    auto si stima solo con la curva di un periodo prima (csv_prima)."""
    from josa_core import studio
    try:
        return studio.previsto_vs_reale_contatore(
            req.get("file"), req.get("tipo") or "dedicato", req.get("csv"), req.get("csv_prima"),
            req.get("contratto_kw"), req.get("sede") or None, req.get("tolleranza_pct") or studio.TOLLERANZA_DEFAULT_PCT)
    except ValueError as e:
        raise _studio_errore(e)


@app.post("/api/v1/traduci", tags=["meta"])
def traduci(req: dict, _=Depends(auth.limite_traduzione)):
    """Traduzione in inglese dei testi dell'interfaccia (pulsante EN). La chiave di Claude
    resta sul server; le stringhe gia' tradotte sono in memoria e non si ripagano.
    Non richiede accesso: il pulsante EN c'e' anche nella home."""
    import os
    from josa_core import traduzione
    try:
        testi = traduzione.controlla(req.get("testi"))
    except OverflowError as e:
        raise HTTPException(status_code=413, detail=str(e))
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e))
    if not os.environ.get("ANTHROPIC_API_KEY", "").strip():
        raise HTTPException(status_code=503, detail="Traduzione non disponibile: ANTHROPIC_API_KEY non configurata sul server.")
    try:
        return traduzione.traduci(testi)
    except Exception as e:
        raise _errore_interno("traduzione", e, 502)


# ============== CONVERSATIONAL LAYER ==============

@app.post("/api/v1/chat/message", tags=["chat"])
async def chat_message(req: dict, _=Depends(auth.richiede_accesso_valido), __=Depends(auth.limite_claude)):
    """Conversational Layer — gestisce un turno della conversazione.
    Riceve la storia della chat e il nuovo messaggio, restituisce la risposta
    di Claude con il profilo dati estratto e il flag pronto_per_analisi.
    """
    import os, re, httpx
    from josa_core.chat_engine import SYSTEM_PROMPT, build_messages, stato_turno, clean_response

    api_key = os.environ.get("ANTHROPIC_API_KEY", "")
    if not api_key:
        raise HTTPException(status_code=500, detail="ANTHROPIC_API_KEY non configurata.")

    history = req.get("history", [])
    message = str(req.get("message", "")).strip()
    if not message:
        raise HTTPException(status_code=422, detail="Messaggio vuoto.")
    if len(message) > MAX_MESSAGGIO_CHAT:
        raise HTTPException(status_code=413, detail=f"Messaggio troppo lungo (massimo {MAX_MESSAGGIO_CHAT} caratteri).")
    if not isinstance(history, list) or len(history) > MAX_TURNI_CHAT:
        raise HTTPException(status_code=413, detail="Conversazione troppo lunga: iniziane una nuova.")
    if any(not isinstance(h, dict) or h.get("role") not in ("user", "assistant") or not isinstance(h.get("content"), str)
           for h in history):
        raise HTTPException(status_code=422, detail="Storia della conversazione non valida.")
    if sum(len(h["content"]) for h in history) > MAX_CARATTERI_STORIA:
        raise HTTPException(status_code=413, detail="Conversazione troppo lunga: iniziane una nuova.")

    messages = build_messages(history, message)

    try:
        import asyncio
        # Claude a volte risponde "occupato" (429/5xx/529): due nuovi tentativi prima di arrendersi
        r, data = None, {}
        async with httpx.AsyncClient(timeout=45.0) as client:
            for tentativo in range(3):
                r = await client.post(
                    "https://api.anthropic.com/v1/messages",
                    headers={"x-api-key": api_key, "anthropic-version": "2023-06-01",
                             "content-type": "application/json"},
                    json={"model": "claude-sonnet-4-6", "max_tokens": 2000,
                          "system": SYSTEM_PROMPT, "messages": messages}
                )
                data = r.json()
                if r.status_code == 200 or r.status_code not in (429, 500, 502, 503, 504, 529):
                    break
                log.warning("[chat] Claude API %s (tentativo %d): %s", r.status_code, tentativo + 1, str(data)[:300])
                await asyncio.sleep(1.5 * (tentativo + 1))
        if r.status_code != 200:
            log.error("[chat] Claude API %s: %s", r.status_code, str(data)[:300])
            raise HTTPException(status_code=502, detail="Il servizio di chat non ha risposto correttamente. Riprova tra poco.")

        full_text = "".join(b.get("text", "") for b in data.get("content", []) if b.get("type") == "text")
        if "<data>" not in full_text or "</data>" not in full_text:
            log.warning("[chat] risposta senza blocco <data> completo (stop_reason=%s)", data.get("stop_reason"))
        profile, pronto, manca = stato_turno(full_text, history)
        visible_text = clean_response(full_text)
        if manca:
            # La risposta annuncia il pulsante ma il motore non ha ancora tutto: lo diciamo chiaramente
            log.warning("[chat] pronto annunciato ma manca: %s", manca)
            for frase in (r"[^.\n]*Avvia analisi infrastruttura[^.\n]*\.?", r"✅?\s*Ho tutto quello che mi serve\.?\s*✅?"):
                visible_text = re.sub(frase, "", visible_text, flags=re.IGNORECASE).strip()
            visible_text += ("\n\n" if visible_text else "") + \
                f"Prima di avviare l'analisi mi serve ancora un dato ({manca.split(': ', 1)[-1]}). Me lo indichi?"

        return {
            "reply": visible_text,
            "profile": profile,
            "pronto": pronto,
            "history": history + [
                {"role": "user", "content": message},
                {"role": "assistant", "content": full_text}
            ]
        }
    except HTTPException:
        raise
    except Exception as e:
        raise _errore_interno("chat", e)


MAX_ELENCO_FLOTTA_BYTES = 2_000_000


@app.post("/api/v1/flotta/elenco", tags=["chat"])
def flotta_elenco(req: dict, _=Depends(auth.richiede_accesso_valido)):
    """Elenco flotta del cliente (Excel .xlsx, CSV o testo incollato) -> modello reale di ogni auto.

    Campi: 'file' (base64) con 'nome_file', oppure 'testo'; facoltativi 'km_giorno' e 'scenario'
    (prudente/base/ottimo). Restituisce le righe abbinate al catalogo, le medie per sede e
    'righe_input' da rimandare in profile.flotta_modelli per l'analisi. Nulla viene salvato."""
    import base64, binascii
    from josa_core.modelli_auto import leggi_elenco, valuta_flotta
    try:
        if req.get("file"):
            try:
                dati = base64.b64decode(str(req["file"]).split(",")[-1], validate=False)
            except (binascii.Error, ValueError):
                raise ValueError("File non leggibile.")
            if len(dati) > MAX_ELENCO_FLOTTA_BYTES:
                raise HTTPException(status_code=413, detail="File troppo grande (massimo 2 MB).")
            from josa_core.modelli_auto.modello_excel import e_modello_y35, leggi_modello
            if e_modello_y35(dati):
                # File Excel Y35 compilato dal cliente: sedi, auto e prezzi -> profilo per l'analisi
                st = leggi_modello(dati)
                return {**st["flotta"], "righe_input": st["profilo"]["flotta_modelli"], "profilo": st["profilo"],
                        "avvisi": st["avvisi"], "mancanti": st["mancanti"], "pronto": st["pronto"]}
            righe = leggi_elenco(dati, str(req.get("nome_file") or ""))
        elif isinstance(req.get("testo"), str) and req["testo"].strip():
            if len(req["testo"]) > MAX_ELENCO_FLOTTA_BYTES:
                raise HTTPException(status_code=413, detail="Elenco troppo lungo.")
            righe = leggi_elenco(req["testo"])
        else:
            raise ValueError("Carica un file Excel o CSV, oppure incolla l'elenco delle auto.")
        if not righe:
            raise ValueError("Nell'elenco non trovo nessuna auto.")
        if len(righe) > 5000:
            raise ValueError("Elenco troppo lungo: massimo 5.000 righe.")
        km = req.get("km_giorno")
        val = valuta_flotta(righe, float(km) if isinstance(km, (int, float)) and km > 0 else None,
                            scenario=str(req.get("scenario") or "base"))
        return {**val, "righe_input": righe}
    except HTTPException:
        raise
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e))
    except Exception as e:
        raise _errore_interno("elenco flotta", e, status=422)


@app.get("/api/v1/flotta/modello-excel", tags=["chat"])
def flotta_modello_excel(esempio: bool = False):
    """File Excel Y35 da far compilare al cliente (sedi, auto, prezzi); esempio=true con dati inventati."""
    from fastapi.responses import Response
    from josa_core.modelli_auto.modello_excel import genera_modello
    nome = "Y35-esempio-compilato.xlsx" if esempio else "Y35-dati-flotta.xlsx"
    return Response(content=genera_modello(esempio),
                    media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                    headers={"Content-Disposition": f'attachment; filename="{nome}"'})


@app.get("/api/v1/flotta/catalogo", tags=["chat"])
def flotta_catalogo():
    """Catalogo dei modelli Y35 con fonti (autonomia WLTP e autonomia reale separate)."""
    from josa_core.modelli_auto import catalogo
    return catalogo()


@app.post("/api/v1/chat/analyze", tags=["chat"])
async def chat_analyze(req: dict, _=Depends(auth.richiede_accesso_valido)):
    """Converte il profilo conversazionale in payload per il motore e lancia l'analisi
    calibrata (ottimizzatore + verifica settimanale + business case), per ogni sede."""
    from app.chat_analysis import run_chat_analysis

    from josa_core.chat_engine import profilo_cumulativo
    profile = req.get("profile") or {}
    history = req.get("history")
    if isinstance(history, list) and len(history) <= MAX_TURNI_CHAT:
        # I dati raccolti in tutta la conversazione, poi quelli del browser (es. scelta del tipo di auto)
        storico = profilo_cumulativo([h for h in history if isinstance(h, dict) and isinstance(h.get("content"), str)])
        storico.pop("pronto_per_analisi", None)
        profile = {**storico, **{k: v for k, v in profile.items() if v not in (None, "", [], {})}}
    try:
        return run_chat_analysis(profile, req.get("catalogo_hardware"))
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e))
    except Exception as e:
        raise _errore_interno("analisi della chat", e)


@app.post("/api/v1/report-cliente", tags=["report"])
def report_cliente(req: schemas.ReportClienteRequest, x_access_token: str = Header(default="")):
    """Report cliente (Fleet Electrification Assessment) in PDF o Word, con il template dei report Y35.
    Solo per il team Y35: richiede il token dell'accesso interno (ACCESS_PASSWORD_INTERNA)."""
    from fastapi.responses import Response
    from app.report_cliente import costruisci_report, slug
    from josa_core.report_cliente import genera_docx, genera_pdf, grafici

    if not auth.token_interno(x_access_token):
        raise HTTPException(status_code=403, detail="Il report cliente si emette solo con l'Accesso team Y35.")
    try:
        analisi = req.analisi
        if not analisi:
            if req.percorso_guidato:
                from app.report_cliente import analisi_da_percorso_guidato
                analisi = analisi_da_percorso_guidato(req.percorso_guidato)
            elif req.profilo:
                from app.chat_analysis import run_chat_analysis
                analisi = run_chat_analysis(req.profilo)
            else:
                raise ValueError("Avvia prima l'analisi dell'infrastruttura.")
        cliente = req.cliente.model_dump()
        cliente["data_emissione"] = cliente["data_emissione"].isoformat() if cliente["data_emissione"] else ""
        doc = costruisci_report(analisi, cliente, grafici, confronto=True)
        dati = genera_pdf(doc) if req.formato == "pdf" else genera_docx(doc)
    except ValueError as e:
        raise HTTPException(status_code=422, detail=str(e))
    except (KeyError, TypeError) as e:
        raise _errore_interno("report cliente (analisi incompleta)", e, status=422)
    except Exception as e:
        raise _errore_interno("report cliente", e)
    mime = "application/pdf" if req.formato == "pdf" else \
        "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
    nome = f"Y35-Fleet-Electrification-Assessment-{slug(req.cliente.ragione_sociale).title()}.{req.formato}"
    return Response(content=dati, media_type=mime, headers={
        "Content-Disposition": f'attachment; filename="{nome}"', "X-Riferimento": doc.meta["riferimento"]})


@app.get("/debug", include_in_schema=False)
def debug_features():
    """Mostra le feature attive nel deployment corrente."""
    import os
    fe_path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "frontend", "index.html")
    with open(fe_path) as f:
        html = f.read()
    
    from josa_core import chat_engine
    import inspect
    ce_src = inspect.getsource(chat_engine)
    
    return {
        "frontend_size": len(html.encode()),
        "features": {
            "chip_tipo_veicolo": "Berlina/Compatta" in html,
            "catalogo_ac_dc": "AC 7.4kW" in html and "DC 150kW" in html,
            "avviso_potenza": "avvisoPotenzeInsuff" in html,
            "gantt_fix": "gantt_veicoli" in open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "engine.py")).read(),
            "consumo_realistico": "consumo_map" in ce_src,
            "catalogo_ce_ac11": "AC 11kW" in ce_src,
            "catalogo_ce_dc150": "DC 150kW" in ce_src,
            "token_30_giorni": "30 giorni" in open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "auth.py")).read(),
            "chat_budget_separato": "budget COLONNINE" in ce_src,
        }
    }

