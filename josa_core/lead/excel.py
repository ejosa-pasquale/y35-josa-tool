"""Foglio Excel della lista lead (come il pilota di dicembre 2026)."""
from __future__ import annotations

import datetime as _dt
import io

BLU, VERDE_CHIARO = "0B5F7D", "D9F0DC"

INTESTAZIONI = ["#", "Azienda", "Sede", "Regione", "Auto aziendali", "Dipendenti", "Adatta", "Momento",
                "Intento", "Punteggio", "Perché ora (segnali)", "Cosa manca", "Aggancio per il primo contatto",
                "Fonti"]


def foglio(righe: list[dict]) -> bytes:
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Font, PatternFill
    from openpyxl.utils import get_column_letter

    wb = Workbook()
    ws = wb.active
    ws.title = "Lead"
    ws.append(INTESTAZIONI)
    for c in ws[1]:
        c.font = Font(bold=True, color="FFFFFF")
        c.fill = PatternFill("solid", fgColor=BLU)
        c.alignment = Alignment(wrap_text=True, vertical="center")
    for i, r in enumerate(sorted(righe, key=lambda r: -(r.get("punteggio") or {}).get("totale", 0)), 1):
        p = r.get("punteggio") or {}
        segnali = r.get("segnali") or []
        perche = "\n".join(f"• {s['descrizione']}" + (f" ({s['data']})" if s.get("data") else "") for s in segnali)
        fonti = "\n".join(dict.fromkeys(s["fonte_url"] for s in segnali))
        ws.append([i, r.get("ragione_sociale") or r.get("nome_cercato"), r.get("comune_sede") or ", ".join(r.get("sedi") or []),
                   r.get("regione"), r.get("auto_aziendali"), r.get("dipendenti"), p.get("adatta"), p.get("momento"),
                   p.get("intento"), p.get("totale"), perche or "Nessun segnale pubblico trovato",
                   r.get("cosa_manca") or r.get("errore") or "", r.get("aggancio") or "", fonti])
        if (p.get("totale") or 0) >= 45:
            ws.cell(row=i + 1, column=10).fill = PatternFill("solid", fgColor=VERDE_CHIARO)
    for row in ws.iter_rows(min_row=2):
        for c in row:
            c.alignment = Alignment(wrap_text=True, vertical="top")
    for i, w in enumerate([4, 28, 22, 16, 10, 11, 9, 9, 9, 10, 70, 36, 44, 50], 1):
        ws.column_dimensions[get_column_letter(i)].width = w
    ws.freeze_panes = "C2"

    note = wb.create_sheet("Come leggere")
    for riga in [
        "Punteggio = 30% Adatta + 40% Momento + 30% Intento (0-100). Verde = 45 o più: da contattare per prime.",
        "Adatta: flotta 50-500 auto (ideale), regione pilota Emilia-Romagna o Lombardia.",
        "Momento: piano flotta con date 100, colonnine previste 85, car policy recente 75, nuova sede 70, annuncio fleet/mobility manager 60, target emissioni 50; flotta già elettrica = massimo 20.",
        "Intento: funzioni del tool usate da chi ha un'email con il dominio dell'azienda (verifica preventivo 100, analisi completa 80, diagnosi 70...). 0 se non ha ancora usato Y35.",
        "I segnali vengono da fonti pubbliche raccolte con la ricerca web: controllare le fonti prima del contatto.",
        f"Generato il {_dt.date.today().strftime('%d/%m/%Y')}.",
    ]:
        note.append([riga])
    note.column_dimensions["A"].width = 140
    for row in note.iter_rows():
        for c in row:
            c.alignment = Alignment(wrap_text=True)
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()
