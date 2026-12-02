"""Report PDF del confronto Gasolio vs Elettrico (brand Y35: blu #0B5F7D, verde #3AA548, Montserrat).

Contenuto: sintesi, ipotesi, prezzi con fonte e data, risultati per gruppo, costo per canale
di ricarica, sensitivita', CO2 evitata e, se forniti, piano di misura e verifica IPMVP,
base di partenza bloccata e risparmio verificato.
"""
from __future__ import annotations

from datetime import date
from io import BytesIO
from pathlib import Path
from xml.sax.saxutils import escape

from reportlab.graphics.charts.barcharts import HorizontalBarChart
from reportlab.graphics.shapes import Drawing, String
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import mm
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.platypus import Image, KeepTogether, Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

from .calcolo import CANALI, DICITURA_IPMVP, eur, num

QUI = Path(__file__).parent
BLU = colors.HexColor("#0B5F7D")
VERDE = colors.HexColor("#3AA548")
GRIGIO = colors.HexColor("#6B7280")
TINTA = colors.HexColor("#E6F0F4")
INK = colors.HexColor("#14232D")
FONT, FONT_B = "Montserrat", "Montserrat-Bold"
ETICHETTE_GRAFICO = {"azienda": "In azienda", "casa": "A casa", "pubblico_ac": "Pubblica AC", "pubblico_dc": "Pubblica DC"}


def _dt(v) -> str:
    """Data ISO -> gg/mm/aaaa (le altre stringhe restano come sono)."""
    if not v:
        return "da definire"
    t = str(v)
    if len(t) >= 10 and t[4] == "-" and t[7] == "-":
        return f"{t[8:10]}/{t[5:7]}/{t[0:4]}"
    return t


def _registra_font() -> None:
    if FONT in pdfmetrics.getRegisteredFontNames():
        return
    pdfmetrics.registerFont(TTFont(FONT, str(QUI / "fonts" / "Montserrat-Regular.ttf")))
    pdfmetrics.registerFont(TTFont(FONT_B, str(QUI / "fonts" / "Montserrat-Bold.ttf")))
    pdfmetrics.registerFontFamily(FONT, normal=FONT, bold=FONT_B, italic=FONT, boldItalic=FONT_B)


def _stili() -> dict:
    base = ParagraphStyle("base", fontName=FONT, fontSize=9, leading=12.5, textColor=INK, spaceAfter=4)
    return {
        "body": base,
        "small": ParagraphStyle("small", parent=base, fontSize=7.5, leading=9.5, textColor=GRIGIO),
        "h1": ParagraphStyle("h1", parent=base, fontName=FONT_B, fontSize=17, leading=21, textColor=BLU, spaceAfter=4),
        "h2": ParagraphStyle("h2", parent=base, fontName=FONT_B, fontSize=12, leading=15, textColor=BLU, spaceBefore=12, spaceAfter=6),
        "th": ParagraphStyle("th", parent=base, fontName=FONT_B, fontSize=7.5, leading=9.5, spaceAfter=0),
        "tc": ParagraphStyle("tc", parent=base, fontSize=7.5, leading=9.5, spaceAfter=0),
        "tn": ParagraphStyle("tn", parent=base, fontSize=7.5, leading=9.5, spaceAfter=0, alignment=2),
        "kv": ParagraphStyle("kv", parent=base, fontName=FONT_B, fontSize=12.5, leading=16, textColor=BLU, spaceAfter=0),
        "kl": ParagraphStyle("kl", parent=base, fontSize=7.5, leading=9.5, textColor=GRIGIO, spaceAfter=0),
    }


def _p(t, st) -> Paragraph:
    return Paragraph(escape(str(t if t is not None else "—")).replace("\n", "<br/>"), st)


def _tab(righe, larghezze, s, num_cols=(), header=True):
    rr = []
    for i, r in enumerate(righe):
        stile_riga = []
        for j, c in enumerate(r):
            if i == 0 and header:
                stile_riga.append(_p(c, s["th"]))
            else:
                stile_riga.append(_p(c, s["tn"] if j in num_cols else s["tc"]))
        rr.append(stile_riga)
    t = Table(rr, colWidths=larghezze, repeatRows=1 if header else 0, hAlign="LEFT")
    st = [("GRID", (0, 0), (-1, -1), 0.25, colors.HexColor("#C7D2DA")), ("VALIGN", (0, 0), (-1, -1), "TOP"),
          ("LEFTPADDING", (0, 0), (-1, -1), 3), ("RIGHTPADDING", (0, 0), (-1, -1), 3),
          ("TOPPADDING", (0, 0), (-1, -1), 2.5), ("BOTTOMPADDING", (0, 0), (-1, -1), 2.5)]
    if header:
        st.append(("BACKGROUND", (0, 0), (-1, 0), TINTA))
    t.setStyle(TableStyle(st))
    return t


def _kpi(voci, s):
    celle = [[_p(v, s["kv"]) for v, _ in voci], [_p(l, s["kl"]) for _, l in voci]]
    w = 174 * mm / len(voci)
    t = Table(celle, colWidths=[w] * len(voci), hAlign="LEFT")
    t.setStyle(TableStyle([("BOX", (0, 0), (-1, -1), 0.5, BLU), ("INNERGRID", (0, 0), (-1, -1), 0.25, colors.HexColor("#C7D2DA")),
                           ("BACKGROUND", (0, 0), (-1, -1), colors.white), ("VALIGN", (0, 0), (-1, -1), "TOP"),
                           ("TOPPADDING", (0, 0), (-1, 0), 6), ("BOTTOMPADDING", (0, 1), (-1, 1), 6)]))
    return t


def _grafico_canali(conf: dict) -> Drawing:
    """Barre orizzontali: EUR/100 km del diesel e di ogni canale di ricarica con prezzo."""
    fl = conf["flotta"]
    etichette = ["Gasolio"]
    valori = [fl["diesel_eur_100km"] or 0.0]
    for v in fl["per_canale"]:
        if v.get("calcolato") and v.get("elettrico_eur_100km") is not None:
            etichette.append(ETICHETTE_GRAFICO.get(v["canale"], v["nome"]))
            valori.append(v["elettrico_eur_100km"])
    if fl.get("elettrico_eur_100km") is not None:
        etichette.append("Mix inserito")
        valori.append(fl["elettrico_eur_100km"])
    h = 18 * len(valori) + 30
    d = Drawing(174 * mm, h)
    bc = HorizontalBarChart()
    bc.x, bc.y, bc.width, bc.height = 95, 15, 174 * mm - 150, h - 25
    bc.data = [list(reversed(valori))]
    bc.categoryAxis.categoryNames = list(reversed(etichette))
    bc.categoryAxis.labels.fontName = FONT
    bc.categoryAxis.labels.fontSize = 7.5
    bc.categoryAxis.labels.dx = -4
    bc.categoryAxis.labels.boxAnchor = "e"
    bc.valueAxis.valueMin = 0
    bc.valueAxis.labels.fontName = FONT
    bc.valueAxis.labels.fontSize = 7
    bc.valueAxis.labelTextFormat = lambda v: num(v, 0)
    bc.bars.strokeWidth = 0
    bc.bars[0].fillColor = VERDE
    n = len(valori)
    bc.bars[(0, n - 1)].fillColor = GRIGIO  # gasolio (ultima dopo l'inversione)
    if fl.get("elettrico_eur_100km") is not None:
        bc.bars[(0, 0)].fillColor = BLU
    bc.barLabelFormat = lambda v: eur(v)
    bc.barLabels.fontName = FONT
    bc.barLabels.fontSize = 7
    bc.barLabels.boxAnchor = "w"
    bc.barLabels.dx = 3
    d.add(bc)
    d.add(String(0, h - 8, "Costo energetico per 100 km (netto IVA detraibile)", fontName=FONT_B, fontSize=8, fillColor=BLU))
    return d


def _pagina(canvas, doc):
    canvas.saveState()
    canvas.setFillColor(BLU)
    canvas.rect(0, A4[1] - 6 * mm, A4[0], 6 * mm, fill=1, stroke=0)
    canvas.setFillColor(VERDE)
    canvas.rect(0, A4[1] - 7.2 * mm, A4[0], 1.2 * mm, fill=1, stroke=0)
    canvas.setFont(FONT, 7)
    canvas.setFillColor(GRIGIO)
    canvas.drawString(18 * mm, 10 * mm, "Y35 – Confronto costi Gasolio vs Elettrico e misura del risparmio (IPMVP opzione B)")
    canvas.drawRightString(A4[0] - 18 * mm, 10 * mm, f"Pagina {doc.page}")
    canvas.restoreState()


def genera_report_pdf(cliente: str, confronto: dict, piano: dict | None = None, base: dict | None = None,
                      verifica: dict | None = None) -> bytes:
    _registra_font()
    s = _stili()
    c = confronto
    fl = c["flotta"]
    oggi = date.today().strftime("%d/%m/%Y")
    buf = BytesIO()
    doc = SimpleDocTemplate(buf, pagesize=A4, leftMargin=18 * mm, rightMargin=18 * mm, topMargin=16 * mm,
                            bottomMargin=18 * mm, title="Confronto costi Gasolio vs Elettrico", author="Y35")
    st: list = []

    logo = Image(str(QUI / "logo-y35.png"), width=26 * mm, height=26 * mm * 96 / 209)
    testa = Table([[logo, [_p("Confronto costi Gasolio vs Elettrico", s["h1"]),
                           _p(f"{cliente + ' · ' if cliente else ''}Report del {oggi}", s["small"])]]],
                  colWidths=[32 * mm, 142 * mm], hAlign="LEFT")
    testa.setStyle(TableStyle([("VALIGN", (0, 0), (-1, -1), "MIDDLE"), ("LEFTPADDING", (0, 0), (-1, -1), 0)]))
    st += [testa, Spacer(1, 8)]

    # ---------------- sintesi
    co2 = c.get("co2") or {}
    st.append(_kpi([
        (eur(fl["diesel_eur_100km"]), "Gasolio ogni 100 km"),
        (eur(fl["elettrico_eur_100km"]), "Elettrico ogni 100 km (mix)"),
        (f"{num(fl['pareggio_eur_kwh'], 3)} €/kWh", "Prezzo dell'energia di pareggio"),
        (eur(fl["risparmio_anno"]) if fl["risparmio_anno"] is not None else "—", f"Risparmio annuo flotta ({fl['veicoli']} {'veicolo' if fl['veicoli'] == 1 else 'veicoli'})"),
    ], s))
    st.append(Spacer(1, 4))
    righe_sint = [f"Risparmio medio per veicolo: {eur(fl['risparmio_veicolo_medio_anno'])} l'anno su "
                  f"{num(fl['km_anno'] / fl['veicoli'] if fl['veicoli'] else 0, 0)} km."]
    if co2.get("riduzione_netta_tco2e_anno") is not None:
        righe_sint.append(f"CO2 evitata: {num(co2['riduzione_netta_tco2e_anno'], 1)} t CO2e l'anno "
                          f"({num(co2.get('riduzione_pct'), 1)}%), {co2.get('dicitura', '')}.")
    st.append(_p(" ".join(righe_sint), s["body"]))

    # ---------------- ipotesi
    st.append(_p("Ipotesi", s["h2"]))
    righe = [["Gruppo", "Veicoli", "km/anno", "Diesel l/100 km", "Elettrico kWh/100 km", "Perdite", "Manut. diesel €/km", "Manut. elettrico €/km"]]
    for g in c["gruppi"]:
        righe.append([g["nome"], str(g["n_veicoli"]), num(g["km_anno"], 0), num(g["consumo_diesel_l100km"], 2),
                      num(g["consumo_el_kwh100km"], 2), f"{num(g['perdite_pct'], 1)}%",
                      num(g["manut_diesel_eur_km"], 3) if g.get("manut_diesel_eur_km") is not None else "non considerata",
                      num(g["manut_el_eur_km"], 3) if g.get("manut_el_eur_km") is not None else "non considerata"])
    st.append(_tab(righe, [36 * mm, 14 * mm, 18 * mm, 20 * mm, 24 * mm, 16 * mm, 22 * mm, 24 * mm], s, num_cols=(1, 2, 3, 4, 5)))
    m = c["mix"]
    f = c["fiscale"]
    st.append(Spacer(1, 4))
    st.append(_p(f"Mix di ricarica: azienda {num(m['azienda'], 1)}%, casa {num(m['casa'], 1)}%, pubblico AC "
                 f"{num(m['pubblico_ac'], 1)}%, pubblico DC {num(m['pubblico_dc'], 1)}%. Fiscalità: IVA {num(f['iva_pct'], 0)}%, "
                 f"detraibile {num(f['detraibile_carburante_pct'], 0)}% sul carburante e {num(f['detraibile_energia_pct'], 0)}% "
                 f"sull'energia" + (" (auto aziendale a uso promiscuo, art. 19-bis1 DPR 633/1972)"
                 if f["detraibile_carburante_pct"] == 40 and f["detraibile_energia_pct"] == 40 else "")
                 + "; i costi confrontati sono al netto dell'IVA detraibile.", s["body"]))

    # ---------------- prezzi e fonti
    st.append(_p("Prezzi, fonti e date", s["h2"]))
    g = c["prezzi"]["gasolio"]
    righe = [["Voce", "Prezzo inserito", "IVA", "Costo netto", "Fonte", "Data"],
             ["Gasolio", f"{num(g['valore'], 3)} €/l", "inclusa" if g["iva_inclusa"] else "esclusa",
              f"{num(g['costo_netto_eur_l'], 3)} €/l", g["fonte"], g["data"]]]
    for v in c["prezzi"]["canali"]:
        p = v.get("prezzo")
        if p is None and not v.get("fotovoltaico"):
            righe.append([v["nome"], "non inserito", "—", "non calcolato", "—", "—"])
            continue
        if p is not None:
            righe.append([v["nome"], f"{num(p['valore'], 3)} €/kWh", "inclusa" if p["iva_inclusa"] else "esclusa",
                          f"{num(v['costo_netto_eur_kwh'], 3)} €/kWh" + (" (con FV)" if v.get("fotovoltaico") else ""),
                          p["fonte"], p["data"]])
        if v.get("fotovoltaico"):
            fv = v["fotovoltaico"]
            righe.append([f"Autoconsumo FV ({num(fv['quota_pct'], 0)}% dell'energia in azienda)", "—", "—",
                          f"{num(fv['costo_netto_eur_kwh'], 3)} €/kWh", fv["fonte"], fv["data"]])
    st.append(_tab(righe, [38 * mm, 24 * mm, 13 * mm, 26 * mm, 55 * mm, 18 * mm], s, num_cols=(1, 3)))

    # ---------------- risultati per gruppo
    st.append(_p("Risultati per gruppo", s["h2"]))
    righe = [["Gruppo", "Gasolio €/100 km", "Elettrico €/100 km", "Pareggio €/kWh", "Risparmio per veicolo/anno", "Risparmio gruppo/anno"]]
    for gr in c["gruppi"]:
        righe.append([gr["nome"], eur(gr["diesel_eur_100km"]), eur(gr["elettrico_eur_100km"]), num(gr["pareggio_eur_kwh"], 3),
                      eur(gr["risparmio_veicolo_anno"]), eur(gr["risparmio_gruppo_anno"])])
    righe.append(["Flotta", eur(fl["diesel_eur_100km"]), eur(fl["elettrico_eur_100km"]), num(fl["pareggio_eur_kwh"], 3),
                  eur(fl["risparmio_veicolo_medio_anno"]), eur(fl["risparmio_anno"])])
    st.append(_tab(righe, [40 * mm, 24 * mm, 26 * mm, 22 * mm, 32 * mm, 30 * mm], s, num_cols=(1, 2, 3, 4, 5)))
    if fl.get("risparmio_manutenzione_anno") is not None:
        st.append(_p(f"Di cui manutenzione: {eur(fl['risparmio_manutenzione_anno'])} l'anno.", s["small"]))

    st.append(Spacer(1, 6))
    st.append(KeepTogether([_grafico_canali(c)]))

    # ---------------- sensitivita'
    sens = c["sensitivita"]
    st.append(_p("Sensitività: risparmio annuo della flotta", s["h2"]))
    intest = ["Scenario di ricarica"] + [f"Gasolio {'+' if v > 0 else ''}{num(v, 0)}%\n{num(p, 3)} €/l"
                                          for v, p in zip(sens["variazioni_gasolio_pct"], sens["prezzi_gasolio_netti"])]
    righe = [intest] + [[r["scenario"]] + [eur(x) for x in r["risparmio_flotta_anno"]] for r in sens["righe"]]
    nv = len(sens["variazioni_gasolio_pct"])
    st.append(_tab(righe, [50 * mm] + [124 * mm / nv] * nv, s, num_cols=tuple(range(1, nv + 1))))

    if co2:
        st.append(_p("CO2 evitata", s["h2"]))
        st.append(_p(f"Baseline diesel {num(co2['baseline_tco2e_anno'], 1)} t CO2e/anno, scenario elettrico "
                     f"{num(co2['progetto_tco2e_anno'], 1)} t CO2e/anno, riduzione {num(co2['riduzione_netta_tco2e_anno'], 1)} t "
                     f"CO2e/anno. {co2.get('dicitura', '')}. Fattori di emissione:", s["body"]))
        st.append(_tab([["Fattore", "Valore", "Fonte"]] + [[x["id"], f"{num(x['valore'], 4)} {x.get('unita', '')}", x.get("fonte", "")]
                                                             for x in co2.get("fattori_usati", [])],
                       [40 * mm, 28 * mm, 106 * mm], s))

    note = c.get("note_calcolo", []) + c.get("avvertenze", [])
    if note:
        st.append(_p("Note di calcolo", s["h2"]))
        st.append(_p("\n".join("• " + n for n in note), s["small"]))

    # ---------------- IPMVP
    if piano:
        st.append(_p("Piano di misura e verifica (IPMVP opzione B)", s["h2"]))
        pb, pm = piano["periodo_base"], piano["periodo_misura"]
        kv = [["Opzione", "B – " + piano["opzione"]["descrizione"]],
              ["Confine", piano["confine"]["descrizione"] + f" Veicoli: {len(piano['confine']['veicoli'])}; colonnine: {len(piano['confine']['colonnine'])}."],
              ["Periodo di partenza", f"{_dt(pb.get('da'))} – {_dt(pb.get('a'))} (12 mesi). {pb['dati']}"],
              ["Periodo di misura", f"{_dt(pm.get('da'))} – {_dt(pm.get('a'))}, report {pm['frequenza_report']}"],
              ["Variabili indipendenti", "; ".join(f"{v['nome']} ({v['fonte']})" for v in piano["variabili_indipendenti"])],
              ["Fonti dei dati", "; ".join(f"{v['grandezza']}: {v['fonte']}" for v in piano["fonti_dati"])],
              ["Formule", "\n".join(piano["formule"])],
              ["Aggiustamenti di routine", piano["aggiustamenti"]["routine"]],
              ["Aggiustamenti straordinari", piano["aggiustamenti"]["straordinari"]],
              ["Responsabilità", "\n".join(f"{k.replace('_', ' ').capitalize()}: {v}" for k, v in piano["responsabilita"].items())],
              ["Base di partenza", piano["base_di_partenza"]]]
        st.append(_tab(kv, [40 * mm, 134 * mm], s, header=False))
        for a in piano.get("avvertenze", []):
            st.append(_p("Attenzione: " + a, s["small"]))

    if base:
        b = base["contenuto"]
        t = b["totali"]
        st.append(KeepTogether([_p("Base di partenza bloccata", s["h2"]), _p(f"Periodo {_dt(b['periodo']['da'])} – {_dt(b['periodo']['a'])}, {t['veicoli']} veicoli, {num(t['km'], 0)} km, "
                     f"{num(t['litri'], 0)} litri: {num(t['l100km'], 2)} l/100 km, {eur(t['eur_km'] * 100)} ogni 100 km, "
                     f"prezzo medio netto {num(t['prezzo_medio_netto_eur_l'], 3)} €/l.", s["body"])]))
        st.append(_p(f"Impronta SHA-256: {base['sha256']}\nFirma del server: {base.get('firma_hmac_sha256') or 'assente'}\n"
                     f"Bloccata il: {base.get('bloccata_il', '')}", s["small"]))

    if verifica:
        v = verifica
        st.append(KeepTogether([_p("Risparmio misurato e verificato secondo il protocollo IPMVP", s["h2"]), _kpi([
            (eur(v["costo_partenza_riportato_eur"]), "Costo di partenza riportato"),
            (eur(v["costo_misurato_eur"]), "Costo misurato"),
            (eur(v["risparmio_verificato_eur"]), "Risparmio verificato"),
            (eur(v["success_fee"]["importo_eur"]) if v.get("success_fee") else "—", "Success fee"),
        ], s)]))
        st.append(Spacer(1, 4))
        pg = v["prezzo_gasolio"]
        st.append(_p(f"Periodo {_dt(v['periodo']['da'])} – {_dt(v['periodo']['a'])}: {num(v['km'], 0)} km, {num(v['kwh'], 0)} kWh "
                     f"({num(v['kwh_km'], 3)} kWh/km). Prezzo del gasolio di partenza {num(pg['partenza_netto_eur_l'], 3)} €/l, "
                     f"riportato a {num(pg['riportato_netto_eur_l'], 3)} €/l ({pg['metodo']}; indice "
                     f"{pg['indice'].get('fonte', '')} {pg['indice'].get('data', '')}).", s["body"]))
        righe = [["Canale", "kWh", "Costo netto", "Base del costo", "Fonte dei dati"]]
        for ch in v["canali"]:
            righe.append([ch["nome"], num(ch["kwh"], 0), eur(ch["costo_netto_eur"]), ch["base_costo"], ch["fonte_dati"]])
        st.append(_tab(righe, [34 * mm, 18 * mm, 24 * mm, 52 * mm, 46 * mm], s, num_cols=(1, 2)))
        if v["aggiustamenti_straordinari"]:
            st.append(Spacer(1, 4))
            righe = [["Aggiustamento straordinario", "Motivazione", "Importo"]]
            for a in v["aggiustamenti_straordinari"]:
                desc = a.get("descrizione", "") + (f" ({', '.join(a['veicoli'])})" if a.get("veicoli") else "")
                righe.append([f"{a['tipo']}: {desc}", a["motivazione"], eur(a["importo_eur"])])
            st.append(_tab(righe, [70 * mm, 80 * mm, 24 * mm], s, num_cols=(2,)))
        if v.get("success_fee"):
            sf = v["success_fee"]
            st.append(_p(f"Success fee: {num(sf['percentuale_pct'], 1)}% del risparmio verificato positivo"
                         + (f", tetto {eur(sf['tetto_eur'])}" if sf.get("tetto_eur") is not None else "")
                         + (" (tetto applicato)" if sf.get("tetto_applicato") else "") + f" = {eur(sf['importo_eur'])}.", s["body"]))
        st.append(_p(f"Controllo della base: impronta {v['controllo_base']['impronta']}, firma {v['controllo_base']['firma']}.", s["small"]))
        for a in v.get("avvertenze", []):
            st.append(_p("Attenzione: " + a, s["small"]))

    st.append(Spacer(1, 10))
    st.append(_p(f"Il risparmio riportato in questo documento è un {DICITURA_IPMVP} quando calcolato sul periodo di misura; "
                 "le stime ex-ante del confronto sono previsioni basate sulle ipotesi indicate. Le emissioni di CO2 seguono "
                 "una metodologia allineata alla ISO 14064-2, verificabile da terza parte.", s["small"]))

    doc.build(st, onFirstPage=_pagina, onLaterPages=_pagina)
    return buf.getvalue()
