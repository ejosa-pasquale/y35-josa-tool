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
    ("Orario tipico della sede", "orario", "Scegli dall'elenco. È l'orario abituale della sede, non di ogni auto"),
    ("Uso delle auto", "profilo", "Auto dei dipendenti / Auto in pool / Furgoni operativi / Consegne"),
    ("% conducenti con ricarica a casa", "pct_casa", "0-100 (standard 0)"),
    ("Carburante al mese della sede (litri)", "litri_mese", "Totale delle auto da sostituire, dal report della carta carburante"),
    ("Spesa carburante al mese della sede (€)", "spesa_mese", "In alternativa ai litri"),
    ("Carburante usato oggi", "carburante_oggi", "Gasolio / Benzina (standard gasolio)"),
    ("Km medi al giorno per auto", "km_giornalieri", "Solo se non ci sono né km né carburante"),
    ("Colonnine AC già installate", "punti_ac_esistenti", "Numero di punti di ricarica"),
    ("Colonnine DC già installate", "punti_dc_esistenti", "Numero di punti di ricarica"),
    ("Posti auto del parcheggio", "n_posti_auto", "Per la verifica del DM 28/10/2025"),
    ("Metri dal quadro elettrico al parcheggio", "lunghezza_dorsale_m", "Distanza indicativa; se non la sai lascia vuoto (30 m)"),
    ("Scavo per la linea", "tipo_scavo", "Asfalto / Terra / Canalina già presente / Non lo so"),
    ("Il quadro elettrico ha spazio e potenza libera?", "quadro_capiente", "Sì / No / Non lo so"),
    ("Come usano l'auto i conducenti", "uso_auto",
     "Solo casa-lavoro / Promiscuo (anche weekend e ferie) / Commerciale (trasferte). Standard: promiscuo"),
    ("Km/anno medi per auto", "km_anno",
     "Totale dell'anno di UNA auto, weekend e trasferte compresi (contratto di noleggio o contachilometri). "
     "Se c'è il dato auto per auto, mettilo nel foglio Auto"),
]

USI_EXCEL = ("Solo casa-lavoro", "Promiscuo (anche weekend e ferie)", "Commerciale (trasferte)")

# Orario tipico della sede: (inizio, fine, le auto restano di notte)
ORARI = {
    "Ufficio (8:30-17:30)": ("08:30", "17:30", False),
    "Giornata lunga (8:00-19:00)": ("08:00", "19:00", False),
    "Due turni (6:00-22:00)": ("06:00", "22:00", False),
    "Le auto rientrano la sera e restano di notte": ("08:30", "17:30", True),
    "Altro (scrivi es. 7-16)": None,
}

AUTO = [
    ("Modello (elettrica o plug-in) *", "Es. Volkswagen Golf eHybrid, Tesla Model Y, Peugeot e-208"),
    ("Quantità", "Standard 1"),
    ("Alimentazione", "BEV (elettrica) / PHEV (plug-in): serve solo se il modello non viene riconosciuto"),
    ("Sede *", "Come nel foglio Sedi; si può lasciare vuota se la sede è una sola"),
    ("Km/anno per auto", "Dal contratto di noleggio o dal contachilometri. Se non ci sono, basta il carburante al mese"),
    ("Carburante al mese per auto (litri)", "Di UNA sola auto di oggi (non il totale della riga se la quantità è più di 1), dal report della carta carburante"),
    ("Spesa carburante al mese per auto (€)", "Di UNA sola auto, in alternativa ai litri"),
    ("Carburante oggi", "Gasolio / Benzina (standard gasolio)"),
    ("Anno", "Anno di immatricolazione o di arrivo, se già in flotta"),
    ("Già in flotta oggi?", "Sì se l'auto elettrica o plug-in c'è già: conta per le colonnine, non per il risparmio"),
    ("Canone plug-in al mese (€)", "Facoltativo. Offerta di noleggio di UNA auto in versione ibrida plug-in, IVA esclusa"),
    ("Canone elettrica al mese (€)", "Facoltativo. Offerta di noleggio di UNA auto in versione elettrica, IVA esclusa"),
    ("In sede (1 / 0,5 / 0)", "Facoltativo. 1 = l'auto viene in sede ogni giorno, 0,5 = circa metà dei giorni, "
                              "0 = non viene in sede (non carica alle colonnine della sede). Vuoto = 1"),
    ("Wallbox a casa", "Facoltativo. Sì / No: il conducente ha (o avrà) la wallbox a casa. Vuoto = quota della sede"),
]

# Guida ai dati del foglio Leggimi: (foglio, dato, obbligatorio, perche' serve, dove trovarlo)
GUIDA = [
    ("Sedi", "Sede", "Sì", "Le colonnine si dimensionano sede per sede.", "Nome breve (es. Milano, Stabilimento 2)."),
    ("Sedi", "Potenza disponibile per le colonnine (kW)", "Sì",
     "Decide quante auto si possono caricare insieme e se serve aumentare il contratto.",
     "Bolletta elettrica della sede (potenza impegnata o disponibile) o il responsabile della manutenzione. Se non la sai, scrivi la potenza del contratto."),
    ("Sedi", "Orario tipico della sede", "No",
     "È il tempo in cui le auto sono parcheggiate e possono caricare. Una scelta per sede, non serve l'orario di ogni auto.",
     "Scegli dall'elenco (ufficio, giornata lunga, due turni, rientro la sera). Standard: ufficio."),
    ("Sedi", "Uso delle auto", "No", "Cambia le abitudini di ricarica.", "Auto dei dipendenti, in pool, furgoni operativi o consegne."),
    ("Sedi", "% conducenti con ricarica a casa", "No", "Chi carica a casa usa meno le colonnine dell'azienda.", "Stima del fleet manager o un breve sondaggio ai conducenti."),
    ("Sedi", "Carburante al mese (litri o €) e tipo", "Km o carburante: almeno uno",
     "Dai litri ricaviamo i km che le auto fanno davvero: servono per dimensionare le colonnine e per il risparmio.",
     "Report mensile della carta carburante (totale della sede). Se c'è il dato per auto, mettilo nel foglio Auto."),
    ("Sedi", "Km medi al giorno per auto", "No", "Solo se mancano sia i km sia il carburante.", "Fleet manager."),
    ("Sedi", "Come usano l'auto i conducenti", "No",
     "Con l'uso promiscuo l'auto fa anche weekend e ferie; con l'uso commerciale fa trasferte lunghe. Le plug-in in quei "
     "km vanno spesso a carburante, le elettriche no; il lunedì chi non ha la wallbox ricarica in sede anche il weekend.",
     "Policy auto aziendale. Standard: promiscuo."),
    ("Sedi", "Km/anno medi per auto", "No",
     "Il totale dell'anno, weekend e trasferte compresi: è la base di spesa e CO2. Non si aggiunge niente sopra.",
     "Contratto di noleggio o fleet manager. Meglio ancora i km di ogni auto nel foglio Auto: le auto non fanno tutte gli stessi km."),
    ("Sedi", "Colonnine AC e DC già installate", "No", "Si contano e non si ricomprano.", "Responsabile della sede."),
    ("Sedi", "Posti auto del parcheggio", "No", "Per verificare l'obbligo di colonnine del DM 28/10/2025.", "Planimetria o conteggio sul posto."),
    ("Sedi", "Metri dal quadro, scavo, spazio nel quadro", "No",
     "Stimano il costo della linea elettrica. 'Non lo so' va bene: usiamo 30 m, scavo in asfalto e quadro nuovo.",
     "Responsabile della manutenzione o dell'impianto elettrico."),
    ("Auto", "Modello (elettrica o plug-in)", "Sì",
     "Per ogni modello usiamo autonomia e consumi reali, non medie generiche.",
     "Il modello che arriverà o che c'è già (es. Volkswagen Golf eHybrid, Tesla Model Y). Se non è ancora deciso, scrivi quello più probabile."),
    ("Auto", "Quantità", "No", "Quante auto di quel modello.", "Standard 1."),
    ("Auto", "Alimentazione", "No", "Serve solo se il modello non è nel nostro catalogo.", "BEV = 100% elettrica, PHEV = ibrida plug-in."),
    ("Auto", "Sede", "Sì, se le sedi sono più di una", "Dice dove l'auto si ricarica.", "La stessa scritta nel foglio Sedi."),
    ("Auto", "Km/anno per auto", "Km o carburante: almeno uno",
     "Km di UNA auto. Il dato che pesa di più: dice quanti km si fanno in elettrico e quanta energia serve.",
     "Contratto di noleggio (km contrattuali) o letture del contachilometri."),
    ("Auto", "Carburante al mese per auto (litri o €) e tipo", "Km o carburante: almeno uno",
     "Il valore è di UNA auto, anche se la riga ha quantità 6. Se mancano i km, li ricaviamo dai litri con il consumo reale medio (6,9 l/100 km gasolio, 7,9 benzina). Con i km e il carburante insieme, i km dimensionano e il carburante dà il risparmio.",
     "Report mensile della carta carburante, auto per auto. Per il totale di tutte le auto usa il foglio Sedi."),
    ("Auto", "Anno", "No", "Distingue generazioni diverse dello stesso modello.", "Libretto o contratto."),
    ("Auto", "Già in flotta oggi?", "No", "Le auto già elettriche contano per le colonnine ma non per il risparmio.", "Sì / No."),
    ("Auto", "Canone plug-in e canone elettrica al mese", "No",
     "Con le due offerte il report dice auto per auto se conviene l'elettrica o la plug-in, contando energia, "
     "carburante e colonnine in più. Senza, il report dice fino a quanti euro al mese di canone in più l'elettrica conviene.",
     "Offerte della società di noleggio per la stessa auto (o la più simile) nelle due versioni, IVA esclusa, stessa durata e stessi km."),
    ("Auto", "In sede (1 / 0,5 / 0)", "No",
     "Le auto che non vengono in sede (0) non caricano alle colonnine della sede: non entrano nel numero di colonnine. "
     "Con la wallbox caricano a casa; senza, caricano alla colonnina pubblica. "
     "Con 0,5 l'auto conta per le colonnine: il giorno di picco può esserci.",
     "Fleet manager: auto dei commerciali o di chi lavora fuori sede. Vuoto = l'auto viene in sede."),
    ("Auto", "Wallbox a casa", "No",
     "Dice dove carica l'auto, soprattutto se non viene in sede.",
     "Sì / No per ogni conducente. Vuoto = la % della sede (foglio Sedi)."),
    ("Azienda", "Prezzi di energia (azienda, casa, colonnina pubblica)", "No",
     "Costo della ricarica nei tre posti.", "Bolletta elettrica (€/kWh totale, IVA esclusa se l'azienda la detrae)."),
    ("Azienda", "Prezzi di gasolio e benzina, consumo delle auto di oggi", "No",
     "Costo dell'auto di oggi; servono anche a passare dagli euro ai litri.", "Report della carta carburante."),
    ("Azienda", "Le wallbox a casa le paga l'azienda?", "No", "Decide se il loro costo entra nell'investimento.", "Policy auto aziendale."),
]

_PROFILI = {"auto dei dipendenti": "Office", "auto in pool": "Pool Car", "furgoni operativi": "Furgoni operativi",
            "consegne": "Last-mile"}

ESEMPIO_AZIENDA = {"Ragione sociale": "Alfa Logistica S.p.A. (esempio)", "Prezzo dell'energia in azienda": 0.27,
                   "Le wallbox a casa le paga l'azienda?": "No"}
ESEMPIO_SEDI = [
    ["Milano", 120, "Ufficio (8:30-17:30)", "Auto dei dipendenti", 40, None, None, "Gasolio", None, 2, 0, 180, 40, "Asfalto", "Sì",
     "Promiscuo (anche weekend e ferie)", None],
    ["Bologna", 60, "Giornata lunga (8:00-19:00)", "Auto dei dipendenti", 20, 1350, None, "Gasolio", None, 0, 0, 60, None, "Non lo so", "Non lo so",
     "Commerciale (trasferte)", None],
]
ESEMPIO_AUTO = [
    ["Volkswagen Golf eHybrid", 6, "PHEV", "Milano", 28000, None, 340, "Gasolio", None, "No", 560, 610],
    ["BMW X1 xDrive30e", 4, "PHEV", "Milano", 32000, None, 390, "Gasolio", None, "No", 720, 760],
    ["Mercedes GLC 300 de", 2, "PHEV", "Milano", 40000, None, None, None, 2024, "Sì"],
    ["Tesla Model Y", 5, "BEV", "Milano", None, 200, None, "Benzina", None, "No"],
    ["Peugeot e-208", 3, "BEV", "Bologna", None, None, None, None, None, "No"],
    ["Jeep Compass PHEV", 4, "PHEV", "Bologna", None, None, None, None, None, "No"],
    ["Renault Kangoo E-Tech", 2, "BEV", "Bologna", None, None, None, None, None, "No"],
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
    v_orario = DataValidation(type="list", formula1='"' + ",".join(ORARI) + '"', allow_blank=True,
                              showErrorMessage=False)       # si puo' scrivere anche un orario diverso
    v_uso = DataValidation(type="list", formula1='"Auto dei dipendenti,Auto in pool,Furgoni operativi,Consegne"', allow_blank=True)
    v_carb = DataValidation(type="list", formula1='"Gasolio,Benzina"', allow_blank=True)
    for v in (v_orario, v_uso, v_carb):
        se.add_data_validation(v)
    v_orario.add("C2:C200")
    v_uso.add("D2:D200")
    v_carb.add("H2:H200")
    v_scavo = DataValidation(type="list", formula1='"Asfalto,Terra,Canalina già presente,Non lo so"', allow_blank=True)
    v_quadro = DataValidation(type="list", formula1='"Sì,No,Non lo so"', allow_blank=True)
    se.add_data_validation(v_scavo)
    se.add_data_validation(v_quadro)
    v_scavo.add("N2:N200")
    v_quadro.add("O2:O200")
    v_uso_auto = DataValidation(type="list", formula1='"' + ",".join(USI_EXCEL) + '"', allow_blank=True)
    se.add_data_validation(v_uso_auto)
    v_uso_auto.add("P2:P200")
    se.column_dimensions["P"].width = 30
    se.column_dimensions["C"].width = 30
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
    v_carb_a = DataValidation(type="list", formula1='"Gasolio,Benzina"', allow_blank=True)
    au.add_data_validation(v_carb_a)
    v_alim.add("C2:C5000")
    v_carb_a.add("H2:H5000")
    v_gia.add("J2:J5000")
    v_in_sede = DataValidation(type="list", formula1='"1,0.5,0"', allow_blank=True, showErrorMessage=False)
    au.add_data_validation(v_in_sede)
    v_in_sede.add("M2:M5000")
    v_wb = DataValidation(type="list", formula1='"Sì,No"', allow_blank=True)
    au.add_data_validation(v_wb)
    v_wb.add("N2:N5000")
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


KM_ANNO_MAX = 80000     # oltre: valore da verificare (forse il totale di piu' auto)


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


def _orario(v) -> Optional[tuple]:
    """(inizio, fine, notte) dall'orario tipico: voce dell'elenco o testo libero 'es. 7-16'."""
    if v in (None, ""):
        return None
    for et, val in ORARI.items():
        if val and _norm(et) == _norm(v):
            return val
    t = str(v)
    import re
    m = re.findall(r"(\d{1,2})(?:[:.,](\d{2}))?", t)
    if len(m) >= 2:
        (h1, m1), (h2, m2) = m[0], m[1]
        notte = bool(re.search(r"nott|sera|rientr", t, re.I))
        return f"{int(h1):02d}:{int(m1 or 0):02d}", f"{int(h2):02d}:{int(m2 or 0):02d}", notte
    if re.search(r"nott|sera|rientr", t, re.I):
        return ORARI["Le auto rientrano la sera e restano di notte"]
    return None


def _ip(voce, riserva):
    try:
        from josa_core import ipotesi
        v = ipotesi.valore(voce)
        return riserva if v is None else v
    except Exception:
        return riserva


def leggi_modello(dati: bytes) -> dict:
    from openpyxl import load_workbook
    from josa_core.chat_engine import STANDARD_Y35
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
    # litri -> spesa al prezzo alla pompa (IVA inclusa, come la spesa del cliente): il calcolo poi
    # toglie l'IVA una volta sola. Lo standard Y35 e' senza IVA, quindi qui si rimette (x 1,22).
    iva = 1.0 + float(_ip("iva_carburante_pct", 22.0)) / 100.0
    prezzo = {"gasolio": profilo.get("prezzo_carburante_eur_l") or STANDARD_Y35["prezzo_carburante_eur_l"] * iva,
              "benzina": profilo.get("prezzo_benzina_eur_l") or STANDARD_Y35["prezzo_benzina_eur_l"] * iva}
    l100 = {"gasolio": profilo.get("consumo_carburante_l100km") or float(_ip("auto_diesel_l100km", 6.9)),
            "benzina": profilo.get("consumo_carburante_l100km") or float(_ip("auto_benzina_l100km", 7.9))}
    giorni = float(_ip("giorni_lavorativi_anno", 220))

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
    sedi, carb_sede = [], {}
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
        o = _orario(g("orario"))
        if o:
            s["finestra_inizio"], s["finestra_fine"], s["notte_in_sede"] = o
        elif g("orario") not in (None, ""):
            avvisi.append(f"{s['nome']}: orario '{g('orario')}' non letto, uso l'orario d'ufficio")
        if g("profilo"):
            s["profilo"] = _PROFILI.get(_norm(g("profilo")), str(g("profilo")))
        from josa_core.uso_auto import normalizza as _uso_norm
        if _uso_norm(g("uso_auto")):
            s["uso_auto"] = _uso_norm(g("uso_auto"))
        elif g("uso_auto") not in (None, ""):
            avvisi.append(f"{s['nome']}: uso dell'auto '{g('uso_auto')}' non letto, uso lo standard (promiscuo)")
        for k in ("pct_casa", "km_giornalieri", "km_anno", "punti_ac_esistenti", "punti_dc_esistenti", "n_posti_auto",
                  "lunghezza_dorsale_m"):
            v = _num(g(k))
            if v is not None:
                s[k] = v
        from josa_core.costo_infrastruttura import tipo_scavo_norm
        if tipo_scavo_norm(g("tipo_scavo")):
            s["tipo_scavo"] = tipo_scavo_norm(g("tipo_scavo"))
        if _si(g("quadro_capiente")) is not None:
            s["quadro_capiente"] = _si(g("quadro_capiente"))
        tipo = "benzina" if "benzin" in _norm(g("carburante_oggi")) else "gasolio"
        carb_sede[s["nome"]] = {"tipo": tipo, "litri_mese": _num(g("litri_mese")), "spesa_mese": _num(g("spesa_mese"))}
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
        # Carburante dell'auto di oggi: litri e spesa all'anno; i km, se mancano, dai litri
        tipo = r.get("carburante_oggi") or carb_sede.get(r.get("sede"), {}).get("tipo") or "gasolio"
        litri = (r["litri_mese"] * 12 if r.get("litri_mese") else
                 r["spesa_mese"] * 12 / prezzo[tipo] if r.get("spesa_mese") else None)
        if litri:
            r["litri_anno_oggi"] = round(litri, 1)        # per auto
            r["spesa_anno_oggi"] = round(r["spesa_mese"] * 12 if r.get("spesa_mese") else litri * prezzo[tipo], 2)
            km_da_litri = litri / l100[tipo] * 100
            if r.get("km_anno") or r.get("km_giorno"):
                km = r.get("km_anno") or r["km_giorno"] * giorni
                l_km = 100 * litri / km
                if l_km < 3.5 or l_km > 12:
                    avvisi.append(f"Auto, riga {r['riga']}: {r['testo']} con {km:,.0f} km/anno e {litri:,.0f} litri/anno "
                                  f"fa {l_km:.1f} l/100 km, da verificare. Uso i km per le colonnine e il carburante "
                                  "per il risparmio".replace(",", "."))
            else:
                r["km_anno"], r["km_da_carburante"] = round(km_da_litri), True
        elif r.get("spesa"):
            r["spesa_anno_oggi"] = r["spesa"]
        km_auto = r.get("km_anno") or (r["km_giorno"] * giorni if r.get("km_giorno") else None)
        if km_auto and km_auto > KM_ANNO_MAX:
            km_txt = f"{km_auto:,.0f}".replace(",", ".")
            avvisi.append(f"Auto, riga {r['riga']}: {r['testo']} risulta a {km_txt} km/anno per auto"
                          + (f" (dal carburante, quantità {r['n']}: forse è il totale della riga e non di una auto?)"
                             if r.get("km_da_carburante") and r["n"] > 1 else "") + ". Da verificare.")

    flotta0 = valuta_flotta(righe)
    for s in sedi:
        rr = [(r, v) for r, v in zip(righe, flotta0["righe"]) if r.get("sede") == s["nome"]
              and v.get("alimentazione") in ("BEV", "PHEV")]
        nuove = [r for r, _ in rr if not r.get("gia_in_flotta")]
        cs = carb_sede.get(s["nome"], {})
        litri_sede = (cs["litri_mese"] * 12 if cs.get("litri_mese") else
                      cs["spesa_mese"] * 12 / prezzo[cs["tipo"]] if cs.get("spesa_mese") else None)
        senza_km = [r for r in nuove if not (r.get("km_anno") or r.get("km_giorno"))]
        n_nuove = sum(r["n"] for r in nuove)
        if litri_sede and n_nuove:
            # carburante della sede: i km delle auto che non li hanno, ripartiti in parti uguali
            km_auto = litri_sede / l100[cs["tipo"]] * 100 / n_nuove
            for r in senza_km:
                r["km_anno"], r["km_da_carburante"] = round(km_auto), True
            s["spesa_carburante_eur_anno"] = round(cs["spesa_mese"] * 12 if cs.get("spesa_mese")
                                                   else litri_sede * prezzo[cs["tipo"]], 2)
        elif nuove and all(r.get("spesa_anno_oggi") for r in nuove):
            s["spesa_carburante_eur_anno"] = round(sum(r["spesa_anno_oggi"] * r["n"] for r in nuove), 2)
        elif any(r.get("spesa_anno_oggi") for r in nuove):
            avvisi.append(f"{s['nome']}: carburante indicato solo per una parte delle auto, "
                          "il risparmio usa km e consumo medio")
        if not rr:
            avvisi.append(f"{s['nome']}: nessuna auto elettrica o plug-in nel foglio Auto")
            continue
        s["n_bev_esistenti"] = sum(r["n"] for r, v in rr if r.get("gia_in_flotta") and v["alimentazione"] == "BEV")
        s["n_phev_esistenti"] = sum(r["n"] for r, v in rr if r.get("gia_in_flotta") and v["alimentazione"] == "PHEV")
        if not s.get("km_giornalieri") and any(not (r.get("km_anno") or r.get("km_giorno")) for r, _ in rr):
            mancanti.append(f"{s['nome']}: km/anno o carburante al mese delle auto (foglio Auto o Sedi)")
        da_carb = sum(r["n"] for r, _ in rr if r.get("km_da_carburante"))
        if da_carb:
            avvisi.append(f"{s['nome']}: km di {da_carb} auto ricavati dal carburante con il consumo reale medio "
                          f"({l100['gasolio']:g} l/100 km gasolio, {l100['benzina']:g} benzina)".replace(".", ","))

    flotta = valuta_flotta(righe)
    for r in flotta["righe"]:
        if r.get("origine") == "non riconosciuto":
            avvisi.append(f"Auto, riga {r['riga']}: '{r['testo']}' non riconosciuta, indica BEV o PHEV")
        elif r.get("origine") == "standard":
            avvisi.append(f"Auto, riga {r['riga']}: '{r['testo']}' non è nel catalogo, valori standard Y35")

    tolte = ("spesa", "spesa_mese", "litri_mese", "spesa_anno_oggi", "litri_anno_oggi")
    profilo.update({
        "sedi": sedi,
        "flotta_modelli": [{k: v for k, v in r.items() if k not in tolte} for r in righe],
        "n_veicoli": sum(r["n"] for r in flotta["righe"] if r.get("alimentazione") in ("BEV", "PHEV")),
        "n_phev": flotta["totale"]["n_phev"], "n_bev": flotta["totale"]["n_bev"],
        "fonte_dati": "modello Excel Y35",
    })
    return {"profilo": profilo, "flotta": flotta, "avvisi": avvisi, "mancanti": mancanti, "pronto": not mancanti}
