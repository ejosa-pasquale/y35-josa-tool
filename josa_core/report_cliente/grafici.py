"""Grafici del report cliente (PNG), con i colori del brand Y35."""
from __future__ import annotations

import io
import os

import matplotlib
matplotlib.use("Agg")
from matplotlib import font_manager  # noqa: E402
import matplotlib.pyplot as plt  # noqa: E402

BLU = "#0B5F7D"
VERDE = "#3AA548"
GRIGIO = "#666666"
ROSSO = "#C8322F"

_FONT_DIR = os.path.join(os.path.dirname(__file__), "fonts")
for _f in ("Montserrat-Regular.ttf", "Montserrat-Bold.ttf"):
    try:
        font_manager.fontManager.addfont(os.path.join(_FONT_DIR, _f))
    except Exception:
        pass
plt.rcParams.update({"font.family": "Montserrat", "font.size": 9, "axes.edgecolor": "#C9D6DC",
                     "axes.labelcolor": "#333333", "xtick.color": "#333333", "ytick.color": "#333333",
                     "axes.spines.top": False, "axes.spines.right": False})


def _eur_k(v, _=None):
    return f"€ {v / 1000:,.0f}k".replace(",", ".")


def _png(fig) -> bytes:
    buf = io.BytesIO()
    fig.savefig(buf, format="png", dpi=170, bbox_inches="tight", facecolor="white")
    plt.close(fig)
    return buf.getvalue()


def profilo_potenza(timeline_kw: list, limite_kw: float, nome: str) -> bytes:
    # slot da 15 minuti dalla mezzanotte (come la simulazione e il grafico del tool)
    ore = [i * 0.25 for i in range(len(timeline_kw))]
    picco = max(timeline_kw or [0])
    if limite_kw and picco and limite_kw > 2.5 * picco:
        limite_kw = 0  # potenza di rete molto superiore: la linea schiaccerebbe il profilo
    fig, ax = plt.subplots(figsize=(7.2, 2.6))
    ax.fill_between(ore, timeline_kw, step="post", color=BLU, alpha=0.22)
    ax.step(ore, timeline_kw, where="post", color=BLU, lw=1.6, label="Potenza di ricarica")
    if limite_kw:
        ax.axhline(limite_kw, color=VERDE, lw=1.4, ls="--", label=f"Limite DLM {limite_kw:,.0f} kW".replace(",", "."))
    attivi = [o for o, p in zip(ore, timeline_kw) if p > 0.01]
    if attivi:
        ax.set_xlim(max(0, min(attivi) - 1), max(attivi) + 1.5)
    ax.xaxis.set_major_formatter(lambda v, _=None: f"{int(v) % 24:02d}:00")
    ax.set_xlabel("Ora del giorno")
    ax.set_ylabel("kW")
    ax.set_ylim(0, max(picco, limite_kw or 0) * 1.25 or 1)
    ax.grid(axis="y", color="#E3EAED", lw=0.6)
    ax.legend(frameon=False, loc="upper right", fontsize=8)
    return _png(fig)


def flusso_cassa(flussi: list, cumulati: list) -> bytes:
    anni = [f"Anno {i + 1}" for i in range(len(flussi))]
    fig, ax = plt.subplots(figsize=(6.4, 2.8))
    ax.bar(anni, flussi, color=[VERDE if f >= 0 else ROSSO for f in flussi], width=0.55, label="Flusso netto annuo")
    ax.plot(anni, cumulati, color=BLU, marker="o", lw=2, label="Cumulato")
    ax.axhline(0, color=GRIGIO, lw=0.8)
    ax.yaxis.set_major_formatter(_eur_k)
    ax.grid(axis="y", color="#E3EAED", lw=0.6)
    ax.legend(frameon=False, fontsize=8, loc="upper center", bbox_to_anchor=(0.5, -0.12), ncol=2)
    return _png(fig)


def sensibilita(etichette: list, van: list) -> bytes:
    fig, ax = plt.subplots(figsize=(6.4, 0.42 * len(etichette) + 0.6))
    y = list(range(len(etichette)))[::-1]
    ax.barh(y, van, color=[BLU if i == 0 else (VERDE if v >= 0 else ROSSO) for i, v in enumerate(van)], height=0.6)
    ax.set_yticks(y)
    ax.set_yticklabels(etichette)
    ax.axvline(0, color=GRIGIO, lw=0.8)
    ax.xaxis.set_major_formatter(_eur_k)
    ax.grid(axis="x", color="#E3EAED", lw=0.6)
    return _png(fig)


def scenari_casa(etichette: list, capex: list, van: list) -> bytes:
    import numpy as np
    x = np.arange(len(etichette))
    fig, ax = plt.subplots(figsize=(6.4, 2.8))
    ax.bar(x - 0.18, capex, width=0.36, color=BLU, label="Investimento (CAPEX)")
    ax.bar(x + 0.18, van, width=0.36, color=[VERDE if v >= 0 else ROSSO for v in van], label="VAN a 5 anni")
    ax.set_xticks(x)
    ax.set_xticklabels([f"Casa {e}" for e in etichette])
    ax.axhline(0, color=GRIGIO, lw=0.8)
    ax.yaxis.set_major_formatter(_eur_k)
    ax.grid(axis="y", color="#E3EAED", lw=0.6)
    ax.legend(frameon=False, fontsize=8, loc="upper center", bbox_to_anchor=(0.5, -0.12), ncol=2)
    return _png(fig)


def ondate(etichette: list, plugin: list, punti: list) -> bytes:
    fig, ax = plt.subplots(figsize=(6.4, 2.6))
    ax.step(etichette, plugin, where="post", color=VERDE, lw=2, marker="o", label="Veicoli plug-in in flotta")
    ax.step(etichette, punti, where="post", color=BLU, lw=2, marker="s", label="Punti AC installati")
    ax.set_ylim(0, max(plugin + punti + [1]) * 1.2)
    ax.grid(axis="y", color="#E3EAED", lw=0.6)
    ax.legend(frameon=False, fontsize=8, loc="upper left")
    return _png(fig)
