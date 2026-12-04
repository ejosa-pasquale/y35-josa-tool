"""Report cliente in Word (.docx), con lo stile dei report Y35 (Montserrat, blu #0B5F7D, verde #3AA548)."""
from __future__ import annotations

import io
import os
import re

from docx import Document
from docx.enum.table import WD_TABLE_ALIGNMENT
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Cm, Pt, RGBColor, Emu

BLU, VERDE = "0B5F7D", "3AA548"
FONT = "Montserrat"
LOGO = os.path.join(os.path.dirname(__file__), "assets", "logo-y35.png")
LARGHEZZA_DXA = 9412  # A4, margini 2,2 cm
ALLINEA = {"l": WD_ALIGN_PARAGRAPH.LEFT, "r": WD_ALIGN_PARAGRAPH.RIGHT, "c": WD_ALIGN_PARAGRAPH.CENTER}


def _el(tag, **attrs):
    e = OxmlElement(tag)
    for k, v in attrs.items():
        e.set(qn(k), str(v))
    return e


def _font(run, size=None, bold=None, italic=None, color=None):
    run.font.name = FONT
    rpr = run._r.get_or_add_rPr()
    rfonts = rpr.find(qn("w:rFonts"))
    if rfonts is None:
        rfonts = _el("w:rFonts")
        rpr.insert(0, rfonts)
    for a in ("w:ascii", "w:hAnsi", "w:cs", "w:eastAsia"):
        rfonts.set(qn(a), FONT)
    if size:
        run.font.size = Pt(size)
    if bold is not None:
        run.font.bold = bold
    if italic is not None:
        run.font.italic = italic
    if color:
        run.font.color.rgb = RGBColor.from_string(color)
    return run


def _testo(par, testo, size=9.5, color="222222", bold=False):
    """Testo con **grassetto** inline."""
    for i, pezzo in enumerate(re.split(r"\*\*", testo or "")):
        if pezzo:
            _font(par.add_run(pezzo), size=size, bold=bold or i % 2 == 1, color=color)


def _spazio(par, prima=0, dopo=120, interl=None):
    pf = par.paragraph_format
    pf.space_before = Pt(prima / 20)
    pf.space_after = Pt(dopo / 20)
    if interl:
        pf.line_spacing = interl


def _stili(doc):
    st = doc.styles
    normal = st["Normal"]
    normal.font.name = FONT
    normal.font.size = Pt(9.5)
    normal.element.get_or_add_rPr()
    rpr = normal.element.rPr
    rfonts = rpr.find(qn("w:rFonts"))
    if rfonts is None:
        rfonts = _el("w:rFonts")
        rpr.insert(0, rfonts)
    for a in ("w:ascii", "w:hAnsi", "w:cs", "w:eastAsia"):
        rfonts.set(qn(a), FONT)
    for nome, size, prima, dopo in (("Heading 1", 15, 0, 200), ("Heading 2", 11.5, 240, 100)):
        h = st[nome]
        h.font.name = FONT
        h.font.size = Pt(size)
        h.font.bold = True
        h.font.italic = False
        h.font.color.rgb = RGBColor.from_string(BLU)
        h.paragraph_format.space_before = Pt(prima / 20)
        h.paragraph_format.space_after = Pt(dopo / 20)
        h.paragraph_format.keep_with_next = True
        hr = h.element.get_or_add_rPr()
        rf = hr.find(qn("w:rFonts"))
        if rf is None:
            rf = _el("w:rFonts")
            hr.insert(0, rf)
        for a in ("w:ascii", "w:hAnsi", "w:cs", "w:eastAsia"):
            rf.set(qn(a), FONT)
        for a in ("w:asciiTheme", "w:hAnsiTheme", "w:cstheme", "w:eastAsiaTheme"):
            if rf.get(qn(a)) is not None:
                del rf.attrib[qn(a)]
    # linea verde sotto i titoli di capitolo
    ppr = st["Heading 1"].element.get_or_add_pPr()
    bdr = _el("w:pBdr")
    bdr.append(_el("w:bottom", **{"w:val": "single", "w:color": VERDE, "w:sz": 8, "w:space": 4}))
    ppr.append(bdr)


def _intestazione(section, testo, piede):
    hp = section.header.paragraphs[0]
    hp.alignment = WD_ALIGN_PARAGRAPH.RIGHT
    hp.add_run().add_picture(LOGO, width=Emu(647700))
    _font(hp.add_run("   " + testo), size=7.5, color="666666")
    fp = section.footer.paragraphs[0]
    fp.alignment = WD_ALIGN_PARAGRAPH.CENTER
    _font(fp.add_run(piede), size=7.5, color="666666")
    r = _font(fp.add_run(), size=7.5, color="666666")
    r._r.append(_el("w:fldChar", **{"w:fldCharType": "begin"}))
    it = _el("w:instrText")
    it.set(qn("xml:space"), "preserve")
    it.text = "PAGE"
    r._r.append(it)
    r._r.append(_el("w:fldChar", **{"w:fldCharType": "separate"}))
    _font(fp.add_run("1"), size=7.5, color="666666")
    fp.add_run()._r.append(_el("w:fldChar", **{"w:fldCharType": "end"}))


def _copertina(doc, m):
    p = doc.add_paragraph()
    _spazio(p, 900, 500)
    p.add_run().add_picture(LOGO, width=Emu(2857500))
    p = doc.add_paragraph()
    _spazio(p, 0, 140)
    _font(p.add_run(m["titolo"]), size=28, bold=True, color=BLU)
    p = doc.add_paragraph()
    _spazio(p, 0, 260)
    _font(p.add_run(m["cliente"]), size=18, bold=True, color=VERDE)
    p = doc.add_paragraph()
    _spazio(p, 0, 300)
    _testo(p, m["sottotitolo"], size=10.5, color="333333")
    for riga in [m["preparato_da"], ("Referente cliente: " + m["referente"]) if m.get("referente") else None,
                 m["data"], f"Rif. {m['riferimento']}"]:
        if riga:
            p = doc.add_paragraph()
            _spazio(p, 0, 40)
            _testo(p, riga, size=9.5, color="333333")
    p = doc.add_paragraph()
    _spazio(p, 400, 0)
    _font(p.add_run(m["nota_copertina"]), size=8.5, italic=True, color="555555")


def _indice(doc, blocchi):
    h = doc.add_paragraph("Indice", style="Heading 1")
    h.paragraph_format.page_break_before = True
    p = doc.add_paragraph()
    r = p.add_run()
    r._r.append(_el("w:fldChar", **{"w:fldCharType": "begin", "w:dirty": "true"}))
    it = _el("w:instrText")
    it.set(qn("xml:space"), "preserve")
    it.text = 'TOC \\o "1-2" \\h \\z \\u'
    r._r.append(it)
    r._r.append(_el("w:fldChar", **{"w:fldCharType": "separate"}))
    # risultato precompilato: le voci si vedono anche prima dell'aggiornamento dei campi
    primo = True
    for b in blocchi:
        if b["t"] not in ("h1", "h2"):
            continue
        q = p if primo else doc.add_paragraph()
        primo = False
        if b["t"] == "h2":
            q.paragraph_format.left_indent = Cm(0.5)
        _spazio(q, 0, 30)
        _font(q.add_run(b["testo"]), size=9 if b["t"] == "h2" else 9.5, bold=b["t"] == "h1",
              color="222222")
    q = doc.add_paragraph()
    rr = q.add_run()
    rr._r.append(_el("w:fldChar", **{"w:fldCharType": "end"}))
    # chiede a Word di aggiornare l'indice (numeri di pagina) all'apertura
    settings = doc.settings.element
    upd = settings.find(qn("w:updateFields"))
    if upd is None:
        settings.append(_el("w:updateFields", **{"w:val": "true"}))


def _bordi_cella(tc_pr, fill):
    b = _el("w:tcBorders")
    for lato in ("top", "left", "bottom", "right"):
        b.append(_el(f"w:{lato}", **{"w:val": "single", "w:color": "C9D6DC", "w:sz": 4}))
    tc_pr.append(b)
    tc_pr.append(_el("w:shd", **{"w:fill": fill, "w:val": "clear"}))
    mar = _el("w:tcMar")
    for lato, v in (("top", 50), ("left", 90), ("bottom", 50), ("right", 90)):
        mar.append(_el(f"w:{lato}", **{"w:type": "dxa", "w:w": v}))
    tc_pr.append(mar)


def _tabella(doc, b):
    cap = doc.add_paragraph()
    _spazio(cap, 120, 60)
    cap.paragraph_format.keep_with_next = True
    _font(cap.add_run(b["didascalia"]), size=8.5, italic=True, color="555555")
    n = len(b["intest"])
    tot = sum(b["larghezze"]) or 1
    larg = [int(LARGHEZZA_DXA * w / tot) for w in b["larghezze"]]
    t = doc.add_table(rows=1 + len(b["righe"]), cols=n)
    t.alignment = WD_TABLE_ALIGNMENT.CENTER
    t.autofit = False
    tbl_pr = t._tbl.tblPr
    tbl_pr.append(_el("w:tblW", **{"w:type": "dxa", "w:w": LARGHEZZA_DXA}))
    tbl_pr.append(_el("w:tblLayout", **{"w:type": "fixed"}))
    for gi, gc in enumerate(t._tbl.tblGrid.findall(qn("w:gridCol"))):
        gc.set(qn("w:w"), str(larg[gi]))
    righe = [b["intest"]] + b["righe"]
    for ri, riga in enumerate(righe):
        row = t.rows[ri]
        tr_pr = row._tr.get_or_add_trPr()
        tr_pr.append(_el("w:cantSplit"))
        if ri == 0:
            tr_pr.append(_el("w:tblHeader"))
        totale = b["totale"] and ri == len(righe) - 1
        for ci in range(n):
            cell = row.cells[ci]
            tc_pr = cell._tc.get_or_add_tcPr()
            tc_pr.append(_el("w:tcW", **{"w:type": "dxa", "w:w": larg[ci]}))
            fill = BLU if ri == 0 else ("E8F2F6" if totale else ("FFFFFF" if ri % 2 else "F6F9FA"))
            _bordi_cella(tc_pr, fill)
            par = cell.paragraphs[0]
            par.alignment = WD_ALIGN_PARAGRAPH.LEFT if ri == 0 or ci == 0 else ALLINEA.get(b["allinea"][ci], WD_ALIGN_PARAGRAPH.LEFT)
            _spazio(par, 0, 0)
            testo = str(riga[ci]) if ci < len(riga) else ""
            _font(par.add_run(testo), size=8.5, bold=ri == 0 or totale,
                  color="FFFFFF" if ri == 0 else "222222")
    dopo = doc.add_paragraph()
    _spazio(dopo, 0, 60)


def _chiave(doc, testo):
    p = doc.add_paragraph()
    ppr = p._p.get_or_add_pPr()
    bdr = _el("w:pBdr")
    bdr.append(_el("w:left", **{"w:val": "single", "w:color": VERDE, "w:sz": 24, "w:space": 8}))
    ppr.append(bdr)
    ppr.append(_el("w:shd", **{"w:fill": "E8F2F6", "w:val": "clear"}))
    p.paragraph_format.left_indent = Pt(8)
    p.alignment = WD_ALIGN_PARAGRAPH.JUSTIFY
    _spazio(p, 60, 160, 1.1)
    if testo.startswith("Messaggio chiave."):
        testo = testo[len("Messaggio chiave."):].strip()
    _font(p.add_run("Messaggio chiave. "), size=9.5, bold=True, color="222222")
    _testo(p, testo, size=9.5)


def genera_docx(doc_model) -> bytes:
    m = doc_model.meta
    doc = Document()
    sec = doc.sections[0]
    sec.page_width, sec.page_height = Cm(21.0), Cm(29.7)
    for lato in ("left_margin", "right_margin"):
        setattr(sec, lato, Cm(2.2))
    sec.top_margin, sec.bottom_margin = Cm(2.0), Cm(2.0)
    sec.different_first_page_header_footer = True
    _stili(doc)
    _intestazione(sec, m["intestazione"], m["piede"])
    cp = doc.core_properties
    cp.author = "EV Field Service Srl"
    cp.title = f"{m['titolo']} – {m['cliente']}"
    cp.subject = m["riferimento"]
    cp.comments = "Emesso dal team Y35" + (f" ({m['emesso_da']})" if m.get("emesso_da") else "")

    _copertina(doc, m)
    _indice(doc, doc_model.blocchi)
    for b in doc_model.blocchi:
        t = b["t"]
        if t == "h1":
            h = doc.add_paragraph(style="Heading 1")
            h.paragraph_format.page_break_before = True
            _font(h.add_run(b["testo"]))
        elif t == "h2":
            h = doc.add_paragraph(style="Heading 2")
            _font(h.add_run(b["testo"]))
        elif t == "p":
            p = doc.add_paragraph()
            p.alignment = WD_ALIGN_PARAGRAPH.JUSTIFY
            _spazio(p, 0, 120, 1.1)
            _testo(p, b["testo"])
        elif t == "nota":
            p = doc.add_paragraph()
            _spazio(p, 0, 100)
            _font(p.add_run(b["testo"]), size=8.5, italic=True, color="555555")
        elif t == "chiave":
            _chiave(doc, b["testo"])
        elif t == "elenco":
            for v in b["voci"]:
                p = doc.add_paragraph(style="List Bullet")
                p.alignment = WD_ALIGN_PARAGRAPH.JUSTIFY
                _spazio(p, 0, 50, 1.1)
                _testo(p, v)
        elif t == "tab":
            _tabella(doc, b)
        elif t == "img":
            p = doc.add_paragraph()
            p.alignment = WD_ALIGN_PARAGRAPH.CENTER
            p.paragraph_format.keep_with_next = True
            _spazio(p, 120, 40)
            p.add_run().add_picture(io.BytesIO(b["png"]), width=Cm(16.6 * b["larghezza"]))
            cap = doc.add_paragraph()
            cap.alignment = WD_ALIGN_PARAGRAPH.CENTER
            _spazio(cap, 0, 160)
            _font(cap.add_run(b["didascalia"]), size=8.5, italic=True, color="555555")
    out = io.BytesIO()
    doc.save(out)
    return out.getvalue()

