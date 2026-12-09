"""Ricerca lead: punteggio, segnali dal tool, API riservata al team, ricerca simulata."""
import io
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from app import auth  # noqa: E402
from app.main import app  # noqa: E402
from josa_core.lead import eventi, punteggio, ricerca  # noqa: E402

client = TestClient(app)


@pytest.fixture(autouse=True)
def pulisci(monkeypatch):
    monkeypatch.delenv("LEAD_EVENTI_FILE", raising=False)
    monkeypatch.setenv("ACCESS_PASSWORD_INTERNA", "team-test")
    eventi._azzera()
    ricerca._cache.clear()
    auth._richieste.clear()
    yield
    eventi._azzera()


def tok_team():
    return auth.genera_token("int")


# ── Punteggio ──
def test_punteggio_retex_come_nel_pilota():
    scheda = {"auto_aziendali": 138, "regione": "Lombardia",
              "segnali": [{"tipo": "colonnine_previste"}]}
    p = punteggio.calcola(scheda)
    assert (p["adatta"], p["momento"], p["intento"]) == (100, 85, 0)
    assert p["totale"] == 64 and p["priorita"] == "alta"


def test_flotta_gia_elettrica_resta_bassa():
    scheda = {"auto_aziendali": 379, "regione": "Lombardia", "quota_elettrica_pct": 95,
              "segnali": [{"tipo": "colonnine_previste"}]}
    p = punteggio.calcola(scheda)
    assert p["momento"] == punteggio.TETTO_GIA_ELETTRICA
    assert p["priorita"] != "alta"


def test_senza_dati_e_fuori_regione():
    p = punteggio.calcola({"regione": "Sicilia"})
    assert p["adatta"] == 45 and p["momento"] == punteggio.SENZA_SEGNALI and p["intento"] == 0


def test_intento_dalle_azioni_nel_tool():
    ev = [{"azione": "stima_co2"}, {"azione": "verifica_preventivo"}, {"azione": "accesso"}]
    punti, motivi = punteggio.punteggio_intento(ev)
    assert punti == 100 and motivi[0] == "Ha verificato un preventivo"


def test_piu_segnali_alzano_il_momento_fino_a_100():
    s = [{"tipo": t} for t in ("piano_flotta_con_date", "colonnine_previste", "target_emissioni")]
    assert punteggio.punteggio_momento({"segnali": s})[0] == 100
    s = [{"tipo": "target_emissioni"}, {"tipo": "nuova_sede"}]
    assert punteggio.punteggio_momento({"segnali": s})[0] == 75


# ── Segnali dal tool ──
def test_solo_domini_aziendali():
    assert eventi.dominio_da_email("Mario.Rossi@Retex.IT") == "retex.it"
    assert eventi.dominio_da_email("mario@gmail.com") == ""
    assert eventi.normalizza_dominio("https://www.chiesi.com/it/") == "chiesi.com"
    assert eventi.normalizza_dominio("<script>") == ""


def test_middleware_registra_le_funzioni_usate():
    r = client.post("/api/v1/carbon/quick", headers={"X-Access-Token": tok_team(), "X-Y35-Dominio": "retex.it"},
                    json={"n_veicoli": 10})
    assert r.status_code < 400, r.text
    assert [e["azione"] for e in eventi.eventi_di("retex.it")] == ["stima_co2"]
    # Le chiamate fallite e i domini personali non contano
    client.post("/api/v1/carbon/quick", headers={"X-Access-Token": tok_team(), "X-Y35-Dominio": "gmail.com"}, json={})
    assert eventi.eventi_di("gmail.com") == []


def test_accesso_email_registra_il_dominio():
    r = client.post("/api/v1/access/email", json={"email": "anna@system-logistics.it", "fonte": "chat"})
    assert r.status_code == 200 and r.json()["dominio"] == "system-logistics.it"
    assert eventi.eventi_di("system-logistics.it")[0]["azione"] == "accesso"
    r = client.post("/api/v1/access/email", json={"email": "anna@libero.it"})
    assert r.json()["dominio"] == ""


def test_eventi_su_file(tmp_path, monkeypatch):
    f = tmp_path / "eventi.jsonl"
    monkeypatch.setenv("LEAD_EVENTI_FILE", str(f))
    eventi.registra("retex.it", "diagnosi")
    eventi._azzera()
    assert eventi.eventi_di("retex.it")[0]["azione"] == "diagnosi"


# ── API riservata al team ──
def test_api_solo_team():
    for metodo, path, body in [("get", "/api/v1/lead/stato", None), ("get", "/api/v1/lead/uso-tool", None),
                               ("post", "/api/v1/lead/aziende", {"aziende": [{"nome": "Retex"}]}),
                               ("post", "/api/v1/lead/excel", {"righe": []})]:
        for token in ("", auth.genera_token("email"), auth.genera_token("pwd")):
            h = {"X-Access-Token": token}
            r = client.get(path, headers=h) if metodo == "get" else client.post(path, headers=h, json=body)
            assert r.status_code == 403, (path, token[:12], r.status_code)
    assert client.get("/api/v1/lead/stato", headers={"X-Access-Token": tok_team()}).status_code == 200


def test_pagina_lead():
    r = client.get("/lead")
    assert r.status_code == 200 and "Trova le aziende" in r.text


def test_senza_chiave_anthropic(monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    r = client.post("/api/v1/lead/aziende", headers={"X-Access-Token": tok_team()}, json={"aziende": [{"nome": "Retex"}]})
    assert r.status_code == 503


# ── Ricerca con Claude simulato ──
SCHEDA = {"trovata": True, "ragione_sociale": "Retex S.p.A.", "sito_web": "www.retex.it", "comune_sede": "Milano",
          "regione": "Lombardia", "settore": "Retail tech", "dipendenti": 562, "auto_aziendali": 138,
          "quota_elettrica_pct": 0, "sedi": ["Milano"], "cosa_manca": "Rinnovo noleggi", "aggancio": "Colonnine Monte Rosa",
          "segnali": [{"tipo": "colonnine_previste", "descrizione": "Colonnine previste in via Monte Rosa", "data": "2024",
                       "fonte_url": "https://example.com/pscl.pdf"},
                      {"tipo": "colonnine_previste", "descrizione": "senza fonte", "data": None, "fonte_url": "nessuna"}]}


class _FintoClaude:
    def __init__(self, risposte):
        self.risposte = list(risposte)
        self.chiamate = []
        self.messages = SimpleNamespace(create=self._create)

    def _create(self, **kw):
        self.chiamate.append(kw)
        return self.risposte.pop(0)


def _risposta(stop, blocchi):
    return SimpleNamespace(stop_reason=stop, content=blocchi, stop_details=None)


def test_scheda_con_pause_turn_e_strumento(monkeypatch):
    finto = _FintoClaude([
        _risposta("pause_turn", [SimpleNamespace(type="server_tool_use", name="web_search")]),
        _risposta("tool_use", [SimpleNamespace(type="tool_use", name="salva_scheda", input=SCHEDA)]),
    ])
    monkeypatch.setattr(ricerca, "_client", finto)
    s = ricerca.scheda_azienda("Retex", "Milano")
    assert len(finto.chiamate) == 2
    assert finto.chiamate[0]["model"] == ricerca.MODELLO
    assert {t["name"] for t in finto.chiamate[0]["tools"]} == {"web_search", "web_fetch", "salva_scheda"}
    assert s["sito_web"] == "retex.it" and s["auto_aziendali"] == 138
    assert len(s["segnali"]) == 1  # il segnale senza fonte e' scartato
    # seconda volta dalla cache, senza chiamare Claude
    assert ricerca.scheda_azienda("retex", "milano")["ragione_sociale"] == "Retex S.p.A."
    assert len(finto.chiamate) == 2


def test_errore_di_rete_non_blocca(monkeypatch):
    class Rotto:
        messages = (SimpleNamespace(create=lambda **kw: (_ for _ in ()).throw(ConnectionError())))
    monkeypatch.setattr(ricerca, "_client", Rotto())
    s = ricerca.scheda_azienda("Azienda X")
    assert s["trovata"] is False and "errore" in s


def test_ricerca_completa_via_api(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "finta")
    eventi.registra("retex.it", "verifica_preventivo")
    monkeypatch.setattr(ricerca, "scheda_azienda", lambda nome, comune="", usa_cache=True: ricerca.normalizza_scheda(SCHEDA, nome))
    r = client.post("/api/v1/lead/aziende", headers={"X-Access-Token": tok_team()},
                    json={"aziende": [{"nome": "Retex", "comune": "Milano"}]})
    assert r.status_code == 200
    rid = r.json()["id"]
    import time
    for _ in range(50):
        s = client.get(f"/api/v1/lead/ricerca/{rid}", headers={"X-Access-Token": tok_team()}).json()
        if s["stato"] != "in_corso":
            break
        time.sleep(0.05)
    assert s["stato"] == "completata"
    riga = s["righe"][0]
    assert riga["punteggio"]["intento"] == 100 and riga["punteggio"]["totale"] == 94

    x = client.post("/api/v1/lead/excel", headers={"X-Access-Token": tok_team()}, json={"righe": s["righe"]})
    assert x.status_code == 200
    from openpyxl import load_workbook
    wb = load_workbook(io.BytesIO(x.content))
    assert wb["Lead"]["B2"].value == "Retex S.p.A." and wb["Lead"]["J2"].value == 94


def test_scoperta_esclude_clienti(monkeypatch):
    finto = _FintoClaude([_risposta("tool_use", [SimpleNamespace(type="tool_use", name="salva_candidate", input={"aziende": [
        {"nome": "Beko", "comune": None, "motivo": "x", "fonte_url": "https://a"},
        {"nome": "KFI", "comune": "Binasco", "motivo": "Colonnine 2026", "fonte_url": "https://b"},
        {"nome": "kfi", "comune": "Binasco", "motivo": "doppione", "fonte_url": "https://b"}]})])])
    monkeypatch.setattr(ricerca, "_client", finto)
    trovate = ricerca.trova_aziende("Lombardia", "", 5, ["Beko"])
    assert [a["nome"] for a in trovate] == ["KFI"]
    assert "Beko" in finto.chiamate[0]["messages"][0]["content"]


def test_esegui_ripassa_contenitore_e_legge_scheda(monkeypatch):
    from types import SimpleNamespace as NS
    from josa_core.lead import ricerca
    chiamate = []
    risposte = [
        NS(content=[NS(type="server_tool_use", name="web_search")], stop_reason="pause_turn",
           container=NS(id="cont_1")),
        NS(content=[NS(type="tool_use", name="salva_scheda", input={"trovata": True, "segnali": []})],
           stop_reason="tool_use", container=None),
    ]

    class Finto:
        def create(self, **kw):
            chiamate.append(kw)
            return risposte[len(chiamate) - 1]

    monkeypatch.setattr(ricerca, "_cliente", lambda: NS(messages=Finto()))
    dati = ricerca._esegui("sys", "req", ricerca.STRUMENTO_SCHEDA)
    assert dati == {"trovata": True, "segnali": []}
    assert "container" not in chiamate[0] and chiamate[1]["container"] == "cont_1"
    for kw in chiamate:
        assert "fallbacks" not in kw and "betas" not in kw
        assert all("strict" not in t for t in kw["tools"])


def test_errore_api_leggibile():
    import anthropic
    import httpx
    from josa_core.lead.ricerca import descrivi_errore
    req = httpx.Request("POST", "https://api.anthropic.com/v1/messages")
    e = anthropic.BadRequestError("x", response=httpx.Response(400, request=req),
                                  body={"type": "error", "error": {"type": "invalid_request_error",
                                                                   "message": "tools.0: bad field"}})
    testo = descrivi_errore(e)
    assert "BadRequestError 400" in testo and "tools.0: bad field" in testo
