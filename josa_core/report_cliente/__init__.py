"""Report cliente Y35 (Fleet Electrification Assessment) in Word e PDF.

Il contenuto si costruisce in app/report_cliente.py; qui solo impaginazione e grafici.
Dipendenze solo pip (python-docx, reportlab, matplotlib): nessun pacchetto di sistema.
"""
from josa_core.report_cliente.word import genera_docx
from josa_core.report_cliente.pdf import genera_pdf

__all__ = ["genera_docx", "genera_pdf"]
