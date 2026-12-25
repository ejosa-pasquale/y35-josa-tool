"""
josa_core.modelli_auto.modello_excel — file Excel che il cliente scarica, compila e ridà al tool.

Tre fogli da compilare (Azienda, Sedi, Auto) piu' un foglio Leggimi. Pochi campi obbligatori
(segnati con *): nome e potenza di ogni sede, modello delle auto e la loro sede (o una sola
sede). Tutto il resto e' facoltativo: se manca vale lo standard Y35 della tabella delle ipotesi,
e il risultato lo elenca tra le ipotesi usate.

genera_modello(esempio=False) -> bytes .xlsx
leggi_modello(bytes) -> {"profilo": ... per l'analisi della chat, "flotta": ..., "avvisi": [...], "pronto": bool}
"""

from __future__ import annotations

import datetime as dt
import io
from typing import Optional

from josa_core.modelli_auto.flotta import _norm, _num, _righe_da_tabella, valuta_flotta

BLU, VERDE, GRIGIO = "0B5F7D", "3AA548", "F2F5F7"

# (etichetta nel file, chiave del profilo, unita', tipo)
AZIENDA = [
    ("Ragione sociale", "ragione_sociale", "", "testo"),
    ("Prezzo dell'energia in azienda", "prezzo_energia_aziendale_eur_kwh", "€/kWh", "num"),
    ("Prezzo dell'energia a casa dei conducenti", "prezzo_energia_domestica_eur_kwh", "€/kWh", "num"),
    ("Prezzo della ricarica pubblica", "prezzo_energia_pubblica_eur_kwh", "€/kWh", "num"),
    ("Prezzo del gasolio", "prezzo_carburante_eur_l", "€/l", "num"),
    ("Prezzo della benzina", "prezzo_benzina_eur_l", "€/l", "num"),
    ("Consumo medio delle auto di oggi", "consumo_carburante_l100km", "l/100 km", "num"),
    ("Le wallbox a casa le paga l'azienda?", "wallbox_a_carico_azienda", "Sì / No", "sino"),
]

SEDI = [
    ("Sede *", "nome", "Nome breve, lo stesso usato nel foglio Auto"),
    ("Potenza disponibile per le colonnine (kW) *", "p_rete_kw", "Potenza libera del contatore per la ricarica; se non la sai, scrivi la potenza del contratto"),
    ("Arrivo in sede (ora)", "finestra_inizio", "Es. 8:30 (standard 9:00)"),
    ("Partenza dalla sede (ora)", "finestra_fine", "Es. 17:30 (standard 18:00)"),
    ("Le auto restano in sede di notte?", "notte_in_sede", "Sì / No"),
    ("Uso delle auto", "profilo", "Auto dei dipendenti / Auto in pool / Furgoni operativi / Consegne"),
    ("% conducenti con ricarica a casa", "pct_casa", "0-100 (standard 0)"),
    ("Km medi al giorno per auto", "km_giornalieri", "Serve solo se nel foglio Auto mancano i km/anno"),
    ("Colonnine AC già installate", "punti_ac_esistenti", "Numero di punti di ricarica"),
    ("Colonnine DC già installate", "punti_dc_esistenti", "Numero di punti di ricarica"),
    ("Posti auto del parcheggio", "n_posti_auto", "Per la verifica del DM 28/10/2025"),
]

AUTO = [
    ("Modello (elettrica o plug-in) *", "Es. Volkswagen Golf eHybrid, Tesla Model Y, Peugeot e-208"),
    ("Quantità", "Standard 1"),
    ("Alimentazione", "BEV (elettrica) / PHEV (plug-in): serve solo se il modello non viene riconosciuto"),
    ("Sede *", "Come nel foglio Sedi; si può lasciare vuota se la sede è una sola"),
    ("Km/anno per auto", "Dal contachilometri o dal contratto di noleggio"),
    ("Anno", "Anno di immatricolazione o di arrivo, se già in flotta"),
    ("Già in flotta oggi?", "Sì se l'auto elettrica o plug-in c'è già: conta per le colonnine, non per il risparmio"),
    ("Spesa carburante oggi (€/anno)", "Dell'auto che verrà sostituita, se la conosci"),
]

# Guida ai dati del foglio Leggimi: (foglio, dato, obbligatorio, perche' serve, dove trovarlo)
GUIDA = [
    ("Sedi", "Sede", "Sì", "Le colonnine si dimensionano sede per sede.", "Nome breve (es. Milano, Stabilimento 2)."),
    ("Sedi", "Potenza disponibile per le colonnine (kW)", "Sì",
     "Decide quante auto si possono caricare insieme e se serve aumentare il contratto.",
     "Bolletta elettrica della sede (potenza impegnata o disponibile) o il responsabile della manutenzione. Se non la sai, scrivi la potenza del contratto."),
    ("Sedi", "Arrivo e partenza dalla sede", "No", "È il tempo in cui le auto possono caricare.", "Orario di lavoro abituale (es. 8:30 e 17:30)."),
    ("Sedi", "Le auto restano in sede di notte?", "No", "Se restano, possono caricare con calma e servono meno colonnine.", "Sì per auto in pool o furgoni, di solito No per le auto dei dipendenti."),
    ("Sedi", "Uso delle auto", "No", "Cambia le abitudini di ricarica.", "Auto dei dipendenti, in pool, furgoni operativi o consegne."),
    ("Sedi", "% conducenti con ricarica a casa", "No", "Chi carica a casa usa meno le colonnine dell'azienda.", "Stima del fleet manager o un breve sondaggio ai conducenti."),
    ("Sedi", "Km medi al giorno per auto", "No", "Serve solo se nel foglio Auto mancano i km/anno.", "Fleet manager."),
    ("Sedi", "Colonnine AC e DC già installate", "No", "Si contano e non si ricomprano.", "Responsabile della sede."),
    ("Sedi", "Posti auto del parcheggio", "No", "Per verificare l'obbligo di colonnine del DM 28/10/2025.", "Planimetria o conteggio sul posto."),
    ("Auto", "Modello (elettrica o plug-in)", "Sì",
     "Per ogni modello usiamo autonomia e consumi reali, non medie generiche.",
     "Il modello che arriverà o che c'è già (es. Volkswagen Golf eHybrid, Tesla Model Y). Se non è ancora deciso, scrivi quello più probabile."),
    ("Auto", "Quantità", "No", "Quante auto di quel modello.", "Standard 1."),
    ("Auto", "Alimentazione", "No", "Serve solo se il modello non è nel nostro catalogo.", "BEV = 100% elettrica, PHEV = ibrida plug-in."),
    ("Auto", "Sede", "Sì, se le sedi sono più di una", "Dice dove l'auto si ricarica.", "La stessa scritta nel foglio Sedi."),
    ("Auto", "Km/anno per auto", "No (ma molto utile)",
     "Il dato che pesa di più: dice quanti km si fanno in elettrico e quanta energia serve.",
     "Contratto di noleggio (km contrattuali), letture del contachilometri, report della carta carburante."),
    ("Auto", "Anno", "No", "Distingue generazioni diverse dello stesso modello.", "Libretto o contratto."),
    ("Auto", "Già in flotta oggi?", "No", "Le auto già elettriche contano per le colonnine ma non per il risparmio.", "Sì / No."),
    ("Auto", "Spesa carburante oggi (€/anno)", "No",
     "Con la spesa reale il risparmio è più preciso.", "Report annuale delle carte carburante (per l'auto che verrà sostituita)."),
    ("Azienda", "Prezzi di energia (azienda, casa, colonnina pubblica)", "No",
     "Costo della ricarica nei tre posti.", "Bolletta elettrica (€/kWh totale, IVA esclusa se l'azienda la detrae)."),
    ("Azienda", "Prezzi di gasolio e benzina, consumo delle auto di oggi", "No",
     "Costo dell'auto di oggi e della parte a carburante delle plug-in.", "Report della carta carburante."),
    ("Azienda", "Le wallbox a casa le paga l'azienda?", "No", "Decide se il loro costo entra nell'investimento.", "Policy auto aziendale."),
]

_PROFILI = {"auto dei dipendenti": "Office", "auto in pool": "Pool Car", "furgoni operativi": "Furgoni operativi",
            "consegne": "Last-mile"}

ESEMPIO_AZIENDA = {"Ragione sociale": "Alfa Logistica S.p.A. (esempio)", "Prezzo dell'energia in azienda": 0.27,
                   "Le wallbox a casa le paga l'azienda?": "No"}
ESEMPIO_SEDI = [
    ["Milano", 120, "08:30", "17:30", "No", "Auto dei dipendenti", 40, None, 2, 0, 180],
    ["Bologna", 60, "08:00", "17:00", "No", "Auto dei dipendenti", 20, None, 0, 0, 60],
]
ESEMPIO_AUTO = [
    ["Volkswagen Golf eHybrid", 6, "PHEV", "Milano", 28000, None, "No", 4100],
    ["BMW X1 xDrive30e", 4, "PHEV", "Milano", 32000, None, "No", 4700],
    ["Mercedes GLC 300 de", 2, "PHEV", "Milano", 40000, 2024, "Sì", None],
    ["Tesla Model Y", 5, "BEV", "Milano", 35000, None, "No", 5100],
    ["Peugeot e-208", 3, "BEV", "Bologna", 18000, None, "No", 2600],
    ["Jeep Compass PHEV", 4, "PHEV", "Bologna", 30000, None, "No", 4400],
    ["Renault Kangoo E-Tech", 2, "BEV", "Bologna", 22000, None, "No", 3500],
]


def genera_modello(esempio: bool = False) -> bytes:
    from openpyxl import Workbook
    from openpyxl.comments import Comment
    from openpyxl.styles import Alignment, Font, PatternFill
    from openpyxl.worksheet.datavalidation import DataValidation

    wb = Workbook()
    testa = Font(name="Montserrat", bold=True, color="FFFFFF")
    riemp = PatternFill("solid", fgColor=BLU)
    obblig = PatternFill("solid", fgColor=VERDE)
    a_capo = Alignment(wrap_text=True, vertical="top")

    ws = wb.active
    ws.title = "Leggimi"
    intro = [
        ("Y35 · Dati per lo studio di elettrificazione della flotta", 15, True),
        ("Con questi dati Y35 calcola quante colonnine servono in ogni sede, quanto costano, quanto si risparmia "
         "e quanta CO2 si evita. Bastano circa 15 minuti.", 11, False),
        ("Cosa fare", 12, True),
        ("1. Foglio Sedi: una riga per ogni sede dove le auto si ricaricheranno.", 11, False),
        ("2. Foglio Auto: una riga per ogni modello (con la quantità) oppure una riga per ogni auto.", 11, False),
        ("3. Foglio Azienda: prezzi di energia e carburante, se li conosci.", 11, False),
        ("4. Rimanda il file a chi te l'ha inviato. Non servono targhe né nomi dei conducenti.", 11, False),
        ("Le colonne con l'intestazione verde e l'asterisco * sono obbligatorie. Le altre si possono lasciare vuote: "
         "useremo valori standard pubblicati (con la fonte) e lo scriveremo nel risultato. Più dati reali = risultato più preciso.", 11, False),
        ("Guida ai dati", 12, True),
    ]
    r = 1
    for t, size, bold in intro:
        c = ws.cell(row=r, column=1, value=t)
        c.font = Font(name="Montserrat", bold=bold, size=size, color=BLU if bold else "000000")
        c.alignment = a_capo
        ws.merge_cells(start_row=r, start_column=1, end_row=r, end_column=5)
        ws.row_dimensions[r].height = 22 if bold else 34
        r += 1
    for j, h in enumerate(("Foglio", "Dato", "Obbligatorio", "Perché serve", "Dove trovarlo"), start=1):
        c = ws.cell(row=r, column=j, value=h)
        c.font, c.fill = testa, riemp
    for riga in GUIDA:
        r += 1
        for j, v in enumerate(riga, start=1):
            c = ws.cell(row=r, column=j, value=v)
            c.alignment = a_capo
            c.font = Font(name="Montserrat", size=10, bold=(j == 3 and v == "Sì"), color=VERDE if (j == 3 and v == "Sì") else "000000")
    for col, w in zip("ABCDE", (11, 30, 15, 44, 40)):
        ws.column_dimensions[col].width = w

    # Azienda
    az = wb.create_sheet("Azienda")
    for j, h in enumerate(("Voce", "Valore", "Unità", "Se vuoto"), start=1):
        c = az.cell(row=1, column=j, value=h)
        c.font, c.fill = testa, riemp
    from josa_core.chat_engine import STANDARD_Y35
    sino = DataValidation(type="list", formula1='"Sì,No"', allow_blank=True)
    az.add_data_validation(sino)
    for i, (et, chiave, um, tipo) in enumerate(AZIENDA, start=2):
        az.cell(row=i, column=1, value=et)
        az.cell(row=i, column=3, value=um)
        std = STANDARD_Y35.get(chiave)
        az.cell(row=i, column=4, value=(f"{std:g} (standard Y35)".replace(".", ",") if isinstance(std, (int, float)) else
                                        "Sì (prudente)" if tipo == "sino" else ""))
        if tipo == "sino":
            sino.add(az.cell(row=i, column=2))
        if esempio and et in ESEMPIO_AZIENDA:
            az.cell(row=i, column=2, value=ESEMPIO_AZIENDA[et])
    for col, w in zip("ABCD", (44, 30, 12, 26)):
        az.column_dimensions[col].width = w

    # Sedi
    se = wb.create_sheet("Sedi")
    for j, (h, _, nota) in enumerate(SEDI, start=1):
        c = se.cell(row=1, column=j, value=h)
        c.font, c.fill, c.alignment = testa, obblig if "*" in h else riemp, a_capo
        c.comment = Comment(nota, "Y35")
        se.column_dimensions[c.column_letter].width = 22
    se.row_dimensions[1].height = 48
    v_sino = DataValidation(type="list", formula1='"Sì,No"', allow_blank=True)
    v_uso = DataValidation(type="list", formula1='"Auto dei dipendenti,Auto in pool,Furgoni operativi,Consegne"', allow_blank=True)
    se.add_data_validation(v_sino)
    se.add_data_validation(v_uso)
    v_sino.add("E2:E200")
    v_uso.add("F2:F200")
    if esempio:
        for r in ESEMPIO_SEDI:
            se.append(r)
    se.freeze_panes = "A2"

    # Auto
    au = wb.create_sheet("Auto")
    for j, (h, nota) in enumerate(AUTO, start=1):
        c = au.cell(row=1, column=j, value=h)
        c.font, c.fill, c.alignment = testa, obblig if "*" in h else riemp, a_capo
        c.comment = Comment(nota, "Y35")
        au.column_dimensions[c.column_letter].width = 34 if j == 1 else 18
    au.row_dimensions[1].height = 48
    v_alim = DataValidation(type="list", formula1='"BEV,PHEV"', allow_blank=True)
    v_gia = DataValidation(type="list", formula1='"Sì,No"', allow_blank=True)
    au.add_data_validation(v_alim)
    au.add_data_validation(v_gia)
    v_alim.add("C2:C5000")
    v_gia.add("G2:G5000")
    if esempio:
        for r in ESEMPIO_AUTO:
            au.append(r)
    au.freeze_panes = "A2"

    for foglio in wb.worksheets:      # stampa: una pagina in larghezza, orizzontale
        foglio.page_setup.orientation = "landscape"
        foglio.page_setup.fitToWidth, foglio.page_setup.fitToHeight = 1, 0
        foglio.sheet_properties.pageSetUpPr.fitToPage = True
    wb.active = 1 if esempio else 0
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def _si(v) -> Optional[bool]:
    t = _norm(v)
    if t in ("si", "s", "yes", "y", "true", "1", "x"):
        return True
    if t in ("no", "n", "false", "0"):
        return False
    return None


def _ora(v) -> Optional[str]:
    if v in (None, ""):
        return None
    if isinstance(v, dt.time):
        return v.strftime("%H:%M")
    if isinstance(v, dt.datetime):
        return v.strftime("%H:%M")
    if isinstance(v, (int, float)) and 0 <= v < 1:      # ora Excel come frazione di giorno
        m = round(v * 24 * 60)
        return f"{m // 60:02d}:{m % 60:02d}"
    if isinstance(v, (int, float)) and 0 <= v <= 24:
        return f"{int(v):02d}:{int(round((v % 1) * 60)):02d}"
    s = str(v).strip().replace(".", ":").replace(",", ":")
    if ":" not in s and s.isdigit():
        s += ":00"
    return s


def e_modello_y35(dati: bytes) -> bool:
    """True se il file Excel ha i fogli Sedi e Auto del modello Y35."""
    try:
        from openpyxl import load_workbook
        wb = load_workbook(io.BytesIO(dati), read_only=True)
        nomi = {_norm(n) for n in wb.sheetnames}
        return "sedi" in nomi and "auto" in nomi
    except Exception:
        return False


def leggi_modello(dati: bytes) -> dict:
    from openpyxl import load_workbook
    wb = load_workbook(io.BytesIO(dati), read_only=True, data_only=True)
    fogli = {_norm(n): wb[n] for n in wb.sheetnames}
    avvisi, mancanti = [], []
    profilo: dict = {}

    # Azienda
    if "azienda" in fogli:
        voci = {_norm(et): (k, tipo) for et, k, _, tipo in AZIENDA}
        for r in fogli["azienda"].iter_rows(min_row=2, values_only=True):
            if not r or r[0] in (None, "") or len(r) < 2 or r[1] in (None, ""):
                continue
            k_tipo = voci.get(_norm(r[0]))
            if not k_tipo:
                continue
            k, tipo = k_tipo
            v = str(r[1]).strip() if tipo == "testo" else _si(r[1]) if tipo == "sino" else _num(r[1])
            if v is not None:
                profilo[k] = v

    # Sedi
    if "sedi" not in fogli:
        raise ValueError("Nel file manca il foglio 'Sedi'. Scarica di nuovo il modello Y35.")
    righe_s = [list(r) for r in fogli["sedi"].iter_rows(values_only=True)]
    intest = [_norm(c) for c in (righe_s[0] if righe_s else [])]
    col = {}
    for et, k, _ in SEDI:
        n = _norm(et)
        if n in intest:
            col[k] = intest.index(n)
    if "nome" not in col:
        raise ValueError("Nel foglio Sedi non trovo la colonna 'Sede'.")
    sedi = []
    for i, r in enumerate(righe_s[1:], start=2):
        g = lambda k: r[col[k]] if k in col and col[k] < len(r) else None  # noqa: E731
        if g("nome") in (None, ""):
            continue
        s = {"nome": str(g("nome")).strip()}
        p = _num(g("p_rete_kw"))
        if p and p > 0:
            s["p_rete_kw"] = p
        else:
            mancanti.append(f"Sedi, riga {i}: potenza disponibile di {s['nome']}")
        for k in ("finestra_inizio", "finestra_fine"):
            if _ora(g(k)):
                s[k] = _ora(g(k))
        if _si(g("notte_in_sede")) is not None:
            s["notte_in_sede"] = _si(g("notte_in_sede"))
        if g("profilo"):
            s["profilo"] = _PROFILI.get(_norm(g("profilo")), str(g("profilo")))
        for k in ("pct_casa", "km_giornalieri", "punti_ac_esistenti", "punti_dc_esistenti", "n_posti_auto"):
            v = _num(g(k))
            if v is not None:
                s[k] = v
        sedi.append(s)
    if not sedi:
        raise ValueError("Il foglio Sedi è vuoto: serve almeno una sede con la sua potenza.")

    # Auto
    if "auto" not in fogli:
        raise ValueError("Nel file manca il foglio 'Auto'.")
    tab = [list(r) for r in fogli["auto"].iter_rows(values_only=True)]
    righe = _righe_da_tabella(tab)
    if not righe:
        raise ValueError("Il foglio Auto è vuoto: serve almeno un modello.")
    nomi = {_norm(s["nome"]): s["nome"] for s in sedi}
    for r in righe:
        if not r.get("sede"):
            if len(sedi) == 1:
                r["sede"] = sedi[0]["nome"]
            else:
                mancanti.append(f"Auto, riga {r['riga']}: sede di {r['testo']}")
        elif _norm(r["sede"]) not in nomi:
            mancanti.append(f"Auto, riga {r['riga']}: la sede '{r['sede']}' non è nel foglio Sedi")
        else:
            r["sede"] = nomi[_norm(r["sede"])]

    flotta = valuta_flotta(righe, giorni_anno=None)
    per_sede = {}
    for r in flotta["righe"]:
        per_sede.setdefault(r.get("sede"), []).append(r)
    for s in sedi:
        rr = [r for r in per_sede.get(s["nome"], []) if r.get("alimentazione") in ("BEV", "PHEV")]
        if not rr:
            avvisi.append(f"{s['nome']}: nessuna auto elettrica o plug-in nel foglio Auto")
            continue
        s["n_bev_esistenti"] = sum(r["n"] for r in rr if r.get("gia_in_flotta") and r["alimentazione"] == "BEV")
        s["n_phev_esistenti"] = sum(r["n"] for r in rr if r.get("gia_in_flotta") and r["alimentazione"] == "PHEV")
        nuove = [r for r in rr if not r.get("gia_in_flotta")]
        if nuove and all(r.get("spesa") for r in nuove):
            s["spesa_carburante_eur_anno"] = round(sum(r["spesa"] * r["n"] for r in nuove), 2)
        elif any(r.get("spesa") for r in nuove):
            avvisi.append(f"{s['nome']}: spesa carburante indicata solo per una parte delle auto, "
                          "il risparmio usa km e consumo medio")
        if not s.get("km_giornalieri") and any(not r.get("km_giorno") for r in rr):
            mancanti.append(f"{s['nome']}: km/anno delle auto (foglio Auto) o km medi al giorno (foglio Sedi)")
    for r in flotta["righe"]:
        if r.get("origine") == "non riconosciuto":
            avvisi.append(f"Auto, riga {r['riga']}: '{r['testo']}' non riconosciuta, indica BEV o PHEV")
        elif r.get("origine") == "standard":
            avvisi.append(f"Auto, riga {r['riga']}: '{r['testo']}' non è nel catalogo, valori standard Y35")

    profilo.update({
        "sedi": sedi,
        "flotta_modelli": [{k: v for k, v in r.items() if k not in ("spesa",)} for r in righe],
        "n_veicoli": sum(r["n"] for r in flotta["righe"] if r.get("alimentazione") in ("BEV", "PHEV")),
        "n_phev": flotta["totale"]["n_phev"], "n_bev": flotta["totale"]["n_bev"],
        "fonte_dati": "modello Excel Y35",
    })
    return {"profilo": profilo, "flotta": flotta, "avvisi": avvisi, "mancanti": mancanti, "pronto": not mancanti}
