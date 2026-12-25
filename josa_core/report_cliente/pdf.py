"""Report cliente in PDF (ReportLab, senza dipendenze di sistema), stesso contenuto e stile del Word."""
from __future__ import annotations

import io
import os
import re
from xml.sax.saxutils import escape

from reportlab.lib import colors
from reportlab.lib.enums import TA_CENTER, TA_JUSTIFY, TA_LEFT, TA_RIGHT
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import cm
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.platypus import (BaseDocTemplate, Frame, Image, KeepTogether, NextPageTemplate, PageBreak,
                                PageTemplate, Paragraph, Spacer, Table, TableStyle, ListFlowable, ListItem)
from reportlab.platypus.tableofcontents import TableOfContents

_DIR = os.path.dirname(__file__)
LOGO = os.path.join(_DIR, "assets", "logo-y35.png")
BLU = colors.HexColor("#0B5F7D")
VERDE = colors.HexColor("#3AA548")
CHIARO = colors.HexColor("#E8F2F6")
BORDO = colors.HexColor("#C9D6DC")
ALT = colors.HexColor("#F6F9FA")
TESTO = colors.HexColor("#222222")
GRIGIO = colors.HexColor("#555555")

_registrati = False


def _font():
    global _registrati
    if _registrati:
        return
    for nome, file in (("Mont", "Montserrat-Regular.ttf"), ("Mont-B", "Montserrat-Bold.ttf"),
                       ("Mont-I", "Montserrat-Italic.ttf"), ("Mont-BI", "Montserrat-BoldItalic.ttf")):
        pdfmetrics.registerFont(TTFont(nome, os.path.join(_DIR, "fonts", file)))
    pdfmetrics.registerFontFamily("Mont", normal="Mont", bold="Mont-B", italic="Mont-I", boldItalic="Mont-BI")
    _registrati = True


def _safe(t: str) -> str:
    """Testo per Paragraph: escape, **grassetto** e caratteri fuori dal sottoinsieme latin di Montserrat."""
    t = escape(str(t or ""))
    t = t.replace("≥", '<font name="Helvetica">≥</font>').replace("≤", '<font name="Helvetica">≤</font>')
    t = t.replace("→", "-&gt;").replace("₂", "<sub>2</sub>")
    return re.sub(r"\*\*(.+?)\*\*", r"<b>\1</b>", t)


def _stili():
    s = {}
    s["p"] = ParagraphStyle("p", fontName="Mont", fontSize=9.2, leading=13.2, textColor=TESTO, alignment=TA_JUSTIFY,
                            spaceAfter=6)
    s["h1"] = ParagraphStyle("h1", fontName="Mont-B", fontSize=15, leading=19, textColor=BLU, spaceAfter=4)
    s["h2"] = ParagraphStyle("h2", fontName="Mont-B", fontSize=11.5, leading=15, textColor=BLU, spaceBefore=10,
                             spaceAfter=5)
    s["cap"] = ParagraphStyle("cap", fontName="Mont-I", fontSize=8.3, leading=11, textColor=GRIGIO, spaceBefore=6,
                              spaceAfter=3)
    s["capc"] = ParagraphStyle("capc", parent=s["cap"], alignment=TA_CENTER, spaceAfter=8)
    s["nota"] = ParagraphStyle("nota", parent=s["cap"], spaceBefore=0, spaceAfter=6)
    s["chiave"] = ParagraphStyle("chiave", parent=s["p"], spaceAfter=0)
    s["th"] = ParagraphStyle("th", fontName="Mont-B", fontSize=8, leading=10, textColor=colors.white)
    s["td"] = ParagraphStyle("td", fontName="Mont", fontSize=8, leading=10, textColor=TESTO)
    s["tdb"] = ParagraphStyle("tdb", parent=s["td"], fontName="Mont-B")
    s["li"] = ParagraphStyle("li", parent=s["p"], spaceAfter=2)
    s["toc1"] = ParagraphStyle("toc1", fontName="Mont-B", fontSize=9.5, leading=15, textColor=TESTO)
    s["toc2"] = ParagraphStyle("toc2", fontName="Mont", fontSize=8.8, leading=13, leftIndent=14, textColor=TESTO)
    return s


class _Doc(BaseDocTemplate):
    def __init__(self, buf, meta, **kw):
        super().__init__(buf, pagesize=A4, leftMargin=2.2 * cm, rightMargin=2.2 * cm, topMargin=2.3 * cm,
                         bottomMargin=2.0 * cm, title=f"{meta['titolo']} – {meta['cliente']}",
                         author="EV Field Service Srl", subject=meta["riferimento"], **kw)
        self.meta = meta
        fr = Frame(self.leftMargin, self.bottomMargin, self.width, self.height, id="f", leftPadding=0,
                   rightPadding=0, topPadding=0, bottomPadding=0)
        self.addPageTemplates([PageTemplate("copertina", [fr]),
                               PageTemplate("corpo", [fr], onPage=self._pagina)])

    def _pagina(self, c, doc):
        w, h = A4
        c.saveState()
        testo = "   " + self.meta["intestazione"]
        c.setFont("Mont", 7.3)
        c.setFillColor(colors.HexColor("#666666"))
        tw = c.stringWidth(testo, "Mont", 7.3)
        x_dx = w - self.rightMargin
        c.drawString(x_dx - tw, h - 1.35 * cm, testo)
        c.drawImage(LOGO, x_dx - tw - 1.8 * cm, h - 1.55 * cm, width=1.8 * cm, height=1.8 * cm * 509 / 1105,
                    mask="auto")
        c.drawCentredString(w / 2, 1.1 * cm, f"{self.meta['piede']}{doc.page}")
        c.restoreState()

    def afterFlowable(self, f):
        liv = getattr(f, "_toc", None)
        if liv is not None:
            self.notify("TOCEntry", (liv, f.getPlainText(), self.page))


def _th_adattato(testo, larghezza_col, st):
    """Intestazione che non spezza le parole: se la parola piu' lunga non entra nella colonna,
    riduce il corpo del carattere (fino a 6 pt) invece di andare a capo a meta' parola."""
    utile = larghezza_col - 9.5
    parole = str(testo or "").split() or [""]
    w = max(pdfmetrics.stringWidth(p, "Mont-B", 8) for p in parole)
    if w <= utile or w <= 0:
        return st["th"]
    fs = max(6.0, 8 * utile / w)
    return ParagraphStyle(f"th{fs:.2f}", parent=st["th"], fontSize=fs, leading=fs + 2)


def _tabella(b, st, larghezza):
    n = len(b["intest"])
    tot = sum(b["larghezze"]) or 1
    cw = [larghezza * w / tot for w in b["larghezze"]]
    al = {"l": TA_LEFT, "r": TA_RIGHT, "c": TA_CENTER}
    dati = [[Paragraph(_safe(x), _th_adattato(x, w, st)) for x, w in zip(b["intest"], cw)]]
    for ri, r in enumerate(b["righe"]):
        tot_riga = b["totale"] and ri == len(b["righe"]) - 1
        riga = []
        for ci in range(n):
            base = st["tdb"] if tot_riga else st["td"]
            sty = base if ci == 0 else ParagraphStyle(f"td{ci}{b['allinea'][ci]}{int(tot_riga)}", parent=base,
                                                      alignment=al.get(b["allinea"][ci], TA_LEFT))
            riga.append(Paragraph(_safe(r[ci] if ci < len(r) else ""), sty))
        dati.append(riga)
    t = Table(dati, colWidths=cw, repeatRows=1)
    comandi = [("BACKGROUND", (0, 0), (-1, 0), BLU), ("GRID", (0, 0), (-1, -1), 0.5, BORDO),
               ("VALIGN", (0, 0), (-1, -1), "MIDDLE"), ("TOPPADDING", (0, 0), (-1, -1), 2.5),
               ("BOTTOMPADDING", (0, 0), (-1, -1), 2.5), ("LEFTPADDING", (0, 0), (-1, -1), 4.5),
               ("RIGHTPADDING", (0, 0), (-1, -1), 4.5)]
    for i in range(1, len(dati)):
        if i % 2 == 0:
            comandi.append(("BACKGROUND", (0, i), (-1, i), ALT))
    if b["totale"]:
        comandi.append(("BACKGROUND", (0, -1), (-1, -1), CHIARO))
    t.setStyle(TableStyle(comandi))
    return t


def _chiave(testo, st, larghezza):
    if testo.startswith("Messaggio chiave."):
        testo = testo[len("Messaggio chiave."):].strip()
    p = Paragraph("<b>Messaggio chiave.</b> " + _safe(testo), st["chiave"])
    t = Table([["", p]], colWidths=[3, larghezza - 3])
    t.setStyle(TableStyle([("BACKGROUND", (0, 0), (0, 0), VERDE), ("BACKGROUND", (1, 0), (1, 0), CHIARO),
                           ("LEFTPADDING", (0, 0), (0, 0), 0), ("RIGHTPADDING", (0, 0), (0, 0), 0),
                           ("LEFTPADDING", (1, 0), (1, 0), 9), ("RIGHTPADDING", (1, 0), (1, 0), 8),
                           ("TOPPADDING", (0, 0), (-1, -1), 6), ("BOTTOMPADDING", (0, 0), (-1, -1), 6)]))
    return [Spacer(1, 3), t, Spacer(1, 9)]


def genera_pdf(doc_model) -> bytes:
    _font()
    m = doc_model.meta
    st = _stili()
    buf = io.BytesIO()
    doc = _Doc(buf, m)
    W = doc.width
    story = []
    # copertina
    story += [Spacer(1, 2.2 * cm), Image(LOGO, width=7.6 * cm, height=7.6 * cm * 509 / 1105, hAlign="LEFT"),
              Spacer(1, 1.0 * cm),
              Paragraph(_safe(m["titolo"]), ParagraphStyle("t", fontName="Mont-B", fontSize=27, leading=32, textColor=BLU)),
              Spacer(1, 0.25 * cm),
              Paragraph(_safe(m["cliente"]), ParagraphStyle("c", fontName="Mont-B", fontSize=18, leading=23, textColor=VERDE)),
              Spacer(1, 0.5 * cm),
              Paragraph(_safe(m["sottotitolo"]), ParagraphStyle("s", fontName="Mont", fontSize=10.5, leading=15, textColor=TESTO)),
              Spacer(1, 0.6 * cm)]
    info = ParagraphStyle("i", fontName="Mont", fontSize=9.5, leading=14, textColor=TESTO)
    for riga in [m["preparato_da"], ("Referente cliente: " + m["referente"]) if m.get("referente") else None,
                 m["data"], f"Rif. {m['riferimento']}"]:
        if riga:
            story.append(Paragraph(_safe(riga), info))
    story += [Spacer(1, 1.2 * cm), Paragraph(_safe(m["nota_copertina"]), ParagraphStyle(
        "n", fontName="Mont-I", fontSize=8.5, leading=12, textColor=GRIGIO))]
    story += [NextPageTemplate("corpo"), PageBreak()]
    # indice
    h = Paragraph("Indice", st["h1"])
    story += [h, _linea(W), Spacer(1, 6)]
    toc = TableOfContents(dotsMinLevel=0)
    toc.levelStyles = [st["toc1"], st["toc2"]]
    story.append(toc)

    for b in doc_model.blocchi:
        t = b["t"]
        if t == "h1":
            story.append(PageBreak())
            p = Paragraph(_safe(b["testo"]), st["h1"])
            p._toc = 0
            story += [p, _linea(W), Spacer(1, 8)]
        elif t == "h2":
            p = Paragraph(_safe(b["testo"]), st["h2"])
            p._toc = 1
            story.append(p)
        elif t == "p":
            story.append(Paragraph(_safe(b["testo"]), st["p"]))
        elif t == "nota":
            story.append(Paragraph(_safe(b["testo"]), st["nota"]))
        elif t == "chiave":
            story += _chiave(b["testo"], st, W)
        elif t == "elenco":
            story.append(ListFlowable([ListItem(Paragraph(_safe(v), st["li"]), leftIndent=12, value="•")
                                       for v in b["voci"]], bulletType="bullet", start="•", leftIndent=12,
                                      bulletFontName="Mont", bulletFontSize=8, bulletColor=VERDE))
            story.append(Spacer(1, 4))
        elif t == "tab":
            cap = Paragraph(_safe(b["didascalia"]), st["cap"])
            tab = _tabella(b, st, W)
            story += [KeepTogether([cap, tab]) if len(b["righe"]) <= 12 else cap, Spacer(1, 6)]
            if len(b["righe"]) > 12:
                story.insert(len(story) - 1, tab)
        elif t == "img":
            from reportlab.lib.utils import ImageReader
            ir = ImageReader(io.BytesIO(b["png"]))
            iw, ih = ir.getSize()
            w = W * b["larghezza"]
            img = Image(io.BytesIO(b["png"]), width=w, height=w * ih / iw)
            story.append(KeepTogether([Spacer(1, 4), img, Paragraph(_safe(b["didascalia"]), st["capc"])]))
    doc.multiBuild(story)
    return buf.getvalue()


def _linea(w):
    t = Table([[""]], colWidths=[w], rowHeights=[1])
    t.setStyle(TableStyle([("LINEBELOW", (0, 0), (-1, -1), 1.2, VERDE), ("TOPPADDING", (0, 0), (-1, -1), 0),
                           ("BOTTOMPADDING", (0, 0), (-1, -1), 0)]))
    return t

