"""
josa_core.tco — Modello finanziario Diesel vs EV (TCO, NPV, Payback, ROI, BCR).

Porting fedele della sezione "Strategic Consulting: Financial Model" del
main.py originale, estratta come funzione pura riusabile da API/frontend.
Non reintroduce il vecchio layer manuale V1G/V2X (disabilitato di default
nell'originale): quel ruolo e' oggi coperto meglio dal motore di
dispacciamento reale (josa_core.ems) e dal confronto CAPEX vs Pay-per-Use
(josa_core.business_model). Questo modulo copre il caso base Diesel vs EV.
"""

from dataclasses import dataclass, field
from josa_core.ipotesi import giorni_anno as _giorni_anno

GIORNI_ANNO = _giorni_anno()   # km giornalieri -> anno (giorni lavorativi, tabella ipotesi)
from typing import Optional

from .utils import npv as _npv, payback_year as _payback_year, TASSO_SCONTO_DEFAULT


@dataclass
class VehicleCostAssumptions:
    """Costi a livello di veicolo (non di infrastruttura), Diesel vs EV.

    Default ricalibrati su dati pubblici (non piu' inventati): studio Motus-E
    "Il TCO per la logistica" (ottobre 2025) su veicoli commerciali leggeri —
    premio di acquisto EV ~59%, manutenzione EV -37%, TCO complessivo EV -21%
    dopo 6 anni. Sono comunque medie di settore: verificare sempre contro i
    listini/preventivi reali del cliente prima di una decisione, specialmente
    per il prezzo di acquisto (il piu' variabile per modello/marca).
    """
    canone_diesel_mese_eur: float = 550.0
    canone_ev_mese_eur: float = 550.0  # allineato al diesel di default: la vecchia versione assumeva
    # un canone EV piu' alto (650) senza fonte — con leasing "a TCO" (sempre piu' diffuso) il canone
    # gia' incorpora il risparmio di carburante, quindi assumere parita' e' piu' prudente e verificabile
    # del vecchio default arbitrario. Personalizzare col preventivo reale del leasing, se disponibile.
    manutenzione_diesel_anno_eur: float = 800.0
    manutenzione_ev_anno_eur: float = 504.0  # -37% vs diesel (Motus-E), non piu' un -62% arbitrario
    prezzo_acquisto_diesel_eur: float = 40000.0
    prezzo_acquisto_ev_eur: float = 63600.0  # +59% vs diesel (Motus-E) — premio piu' realistico
    # del vecchio +20%: il vecchio default SOTTOSTIMAVA il vero costo di acquisto EV.
    incentivo_ev_eur: float = 5000.0  # verificare sempre il bando attivo: soggetto a esaurimento fondi
    # (es. incentivi FUA 2026 in Italia risultavano esauriti al momento della verifica)
    valore_residuo_diesel_pct_5y: float = 37.2  # dati mercato usato italiano 2026 (alVolante)
    valore_residuo_ev_pct_5y: float = 46.1  # idem — l'EV deprezza PIU' del diesel in Italia oggi,
    # non meno: il vecchio default (35% vs 25%, EV migliore) era ottimistico e non verificato,
    # esattamente il tipo di assunzione silenziosamente favorevole che va evitata quanto quelle sfavorevoli.
    costo_gestione_diesel_annuo_eur: float = 150.0  # NUOVO: tempo/logistica rifornimento diesel
    # (deviazioni al distributore, gestione fuel card) — prima assente, mentre il costo equivalente
    # lato EV (staff_ext_annuo_eur, gestione ricarica pubblica) era gia' conteggiato: asimmetria
    # corretta qui, non un valore a favore dell'uno o dell'altro.
    costo_restrizioni_diesel_annuo_eur: float = 0.0  # opzionale: ZTL, accessi limitati, congestion
    # charge — sempre piu' rilevanti nei centri urbani italiani ma molto variabili per comune/settore
    # di attivita': lasciato a 0 di default (non inventare un numero senza contesto locale), ma il
    # cliente puo' valorizzarlo se la sua flotta opera in zone con restrizioni diesel reali.


@dataclass
class FinancialAssumptions:
    orizzonte_anni: int = 10
    tasso_sconto: float = TASSO_SCONTO_DEFAULT
    modalita: str = "leasing"  # "leasing" | "acquisto"


@dataclass
class TCOReconciliationRow:
    voce: str
    diesel_eur: float
    ev_eur: float
    delta_eur: float  # Diesel - EV, positivo = EV piu' conveniente


@dataclass
class TCOResult:
    risparmio_operativo_annuo_eur: float
    capex_differenziale_t0_eur: float
    npv_eur: float
    payback_anni: Optional[int]
    delta_tco_eur: float
    roi_netto_pct: float
    benefit_cost_ratio: float
    diesel_costo_annuo_eur: float
    ev_costo_annuo_eur: float
    diesel_tco_totale_eur: float
    ev_tco_totale_eur: float
    reconciliation: list  # list[TCOReconciliationRow]
    cashflow_annuo_eur: list  # lunghezza orizzonte_anni + 1 (anno 0 incluso)
    cashflow_cumulativo_eur: list
    cashflow_cumulativo_scontato_eur: list
    # Break-even in km — quanti km totali di flotta prima che l'EV si ripaghi
    km_totali_per_anno: float = 0.0           # km flotta/anno (derivato da fleet_km_day_total)
    km_breakeven_ev_vs_diesel: Optional[float] = None  # None se mai raggiunto


@dataclass
class BreakEvenResult:
    """Soglie di convenienza EV vs Diesel — porting fedele del tab 'Break-even EV'
    del modello Streamlit originale. Risponde a: cosa deve succedere perché lo
    scenario EV diventi (o resti) conveniente in TCO, non solo "è conveniente sì/no".
    """
    stato: str  # "EV conveniente" | "EV non conveniente"
    quota_interna_attuale_pct: float
    quota_interna_breakeven_pct: Optional[float]  # None se il breakeven non è raggiungibile aumentando la quota
    quota_interna_breakeven_raggiungibile: bool  # False = anche al 100% di ricarica interna il gap non si chiude
    gap_quota_interna_pt: Optional[float]  # punti percentuali mancanti, 0 se già sufficiente
    energia_interna_richiesta_kwh_g: Optional[float]
    gap_energia_interna_kwh_g: Optional[float]
    prezzo_medio_attuale_eur_kwh: float
    prezzo_medio_breakeven_eur_kwh: Optional[float]
    prezzo_pubblico_breakeven_eur_kwh: Optional[float]
    capex_massimo_sostenibile_eur: float
    capex_margine_o_gap_eur: float  # positivo = margine disponibile, negativo = quanto va ridotto/incentivato
    # Serie per i grafici di sensitività (stessa logica dell'originale: 51 punti)
    sensitivita_quota_interna_pct: list  # asse x: 0-100%
    sensitivita_quota_interna_delta_tco: list  # asse y: delta TCO corrispondente
    sensitivita_prezzo_pubblico_eur_kwh: list  # asse x
    sensitivita_prezzo_pubblico_delta_tco: list  # asse y
    azioni_consigliate: list  # frasi pronte, stesso stile dell'originale


def compute_breakeven_analysis(
    tco_result: "TCOResult",
    e_int_kwh_g: float,
    e_tot_kwh_g: float,
    prezzo_energia_privato_eur_kwh: float,
    prezzo_energia_pubblico_eur_kwh: float,
    orizzonte_anni: int,
    k_iva: float = 1.0,
) -> "BreakEvenResult":
    """Calcola le soglie di break-even a partire da un TCOResult già calcolato.

    Fedele alla logica originale: individua di quanto dovrebbe cambiare il mix
    di ricarica (interna vs pubblica) o il prezzo dell'energia perché il Delta
    TCO (Diesel - EV) passi da negativo a zero, e quanto CAPEX aggiuntivo il
    business case potrebbe sostenere mantenendo tutto il resto fisso.
    """
    diesel_tco = tco_result.diesel_tco_totale_eur
    ev_tco = tco_result.ev_tco_totale_eur
    delta_tco = tco_result.delta_tco_eur
    capex_delta0 = tco_result.capex_differenziale_t0_eur

    e_ext_kwh_g = max(0.0, e_tot_kwh_g - e_int_kwh_g)
    # k_iva: IVA non detraibile, come nel TCO; i prezzi soglia restano senza IVA
    ev_energy_y = (e_int_kwh_g * prezzo_energia_privato_eur_kwh + e_ext_kwh_g * prezzo_energia_pubblico_eur_kwh) * GIORNI_ANNO * k_iva

    total_energy_y = max(0.0, e_tot_kwh_g * GIORNI_ANNO)
    internal_share = (e_int_kwh_g / e_tot_kwh_g) if e_tot_kwh_g > 0 else 0.0
    external_share = max(0.0, 1.0 - internal_share)
    current_avg_price = (ev_energy_y / k_iva / total_energy_y) if total_energy_y > 0 else 0.0

    ev_tco_without_energy = ev_tco - (ev_energy_y * orizzonte_anni)
    max_energy_cost_y = ((diesel_tco - ev_tco_without_energy) / orizzonte_anni) if orizzonte_anni > 0 else None
    target_avg_price = (max_energy_cost_y / k_iva / total_energy_y) if (max_energy_cost_y is not None and total_energy_y > 0) else None

    spread_pub_int = prezzo_energia_pubblico_eur_kwh - prezzo_energia_privato_eur_kwh
    required_internal_share = None
    required_internal_share_raggiungibile = True
    if target_avg_price is not None and spread_pub_int > 0:
        raw = (prezzo_energia_pubblico_eur_kwh - target_avg_price) / spread_pub_int
        required_internal_share = max(0.0, min(1.0, raw))
        required_internal_share_raggiungibile = raw <= 1.0  # raw<0 = gia' ampiamente sufficiente, non "irraggiungibile"
    elif target_avg_price is not None and target_avg_price >= current_avg_price:
        required_internal_share = 0.0
        required_internal_share_raggiungibile = True

    if required_internal_share is not None:
        required_internal_kwh = required_internal_share * e_tot_kwh_g
        gap_share_pt = max(0.0, (required_internal_share - internal_share) * 100.0)
        gap_kwh = max(0.0, required_internal_kwh - e_int_kwh_g)
    else:
        required_internal_kwh = None
        gap_share_pt = None
        gap_kwh = None

    target_public_price = None
    if target_avg_price is not None and external_share > 1e-9:
        target_public_price = (target_avg_price - internal_share * prezzo_energia_privato_eur_kwh) / external_share

    max_capex_delta0 = capex_delta0 + delta_tco
    capex_gap = max_capex_delta0 - capex_delta0  # == delta_tco, esplicitato per chiarezza semantica

    # --- Serie di sensitività (51 punti, stessa risoluzione dell'originale) ---
    n_points = 51
    shares = [i / (n_points - 1) for i in range(n_points)]
    avg_prices = [s * prezzo_energia_privato_eur_kwh + (1 - s) * prezzo_energia_pubblico_eur_kwh for s in shares]
    delta_tco_by_share = [
        diesel_tco - (ev_tco_without_energy + total_energy_y * p * k_iva * orizzonte_anni)
        for p in avg_prices
    ]

    sens_pub_prices = []
    delta_tco_by_pub = []
    if total_energy_y > 0 and external_share > 1e-9:
        max_price = max(prezzo_energia_pubblico_eur_kwh * 1.5, prezzo_energia_privato_eur_kwh * 1.5, 0.1)
        sens_pub_prices = [i / (n_points - 1) * max_price for i in range(n_points)]
        for pp in sens_pub_prices:
            avg_p = internal_share * prezzo_energia_privato_eur_kwh + external_share * pp
            delta_tco_by_pub.append(diesel_tco - (ev_tco_without_energy + total_energy_y * avg_p * k_iva * orizzonte_anni))

    azioni = []
    if required_internal_share is not None and gap_share_pt and gap_share_pt > 0:
        if required_internal_share_raggiungibile:
            azioni.append(f"Portare la quota di ricarica interna almeno al {required_internal_share*100:.1f}% (+{gap_share_pt:.1f} punti)")
        else:
            azioni.append(
                f"Anche portando la ricarica interna al 100% il gap non si chiude da solo — "
                f"serve anche agire su prezzo energia e/o CAPEX (vedi sotto)"
            )
    if target_public_price is not None and 0 < target_public_price < prezzo_energia_pubblico_eur_kwh:
        azioni.append(f"Negoziare il prezzo di ricarica pubblica sotto €{target_public_price:.3f}/kWh")
    if capex_gap < 0:
        azioni.append(f"Ridurre o incentivare il CAPEX differenziale di circa {abs(capex_gap):,.0f} EUR")
    if not azioni:
        azioni.append("Il mix e i costi attuali sono già sufficienti a rendere competitivo lo scenario EV.")

    return BreakEvenResult(
        stato="EV conveniente" if delta_tco >= 0 else "EV non conveniente",
        quota_interna_attuale_pct=internal_share * 100.0,
        quota_interna_breakeven_pct=(required_internal_share * 100.0 if required_internal_share is not None else None),
        quota_interna_breakeven_raggiungibile=required_internal_share_raggiungibile,
        gap_quota_interna_pt=gap_share_pt,
        energia_interna_richiesta_kwh_g=required_internal_kwh,
        gap_energia_interna_kwh_g=gap_kwh,
        prezzo_medio_attuale_eur_kwh=current_avg_price,
        prezzo_medio_breakeven_eur_kwh=target_avg_price,
        prezzo_pubblico_breakeven_eur_kwh=target_public_price,
        capex_massimo_sostenibile_eur=max_capex_delta0,
        capex_margine_o_gap_eur=capex_gap,
        sensitivita_quota_interna_pct=[s * 100.0 for s in shares],
        sensitivita_quota_interna_delta_tco=delta_tco_by_share,
        sensitivita_prezzo_pubblico_eur_kwh=sens_pub_prices,
        sensitivita_prezzo_pubblico_delta_tco=delta_tco_by_pub,
        azioni_consigliate=azioni,
    )


def compute_tco_analysis(
    n_veicoli: int,
    fleet_km_day_total: float,
    diesel_km_l: float,
    diesel_eur_l: float,
    e_int_kwh_g: float,
    e_ext_kwh_g: float,
    prezzo_energia_privato_eur_kwh: float,
    prezzo_energia_pubblico_eur_kwh: float,
    infra_capex_eur: float,
    infra_om_annuo_eur: float,
    staff_ext_annuo_eur: float,
    vehicle_costs: VehicleCostAssumptions,
    financial: FinancialAssumptions,
    e_home_kwh_g: float = 0.0,
    prezzo_energia_domestica_eur_kwh: Optional[float] = None,
    carburante_phev_annuo_eur: float = 0.0,
    k_iva: float = 1.0,
    risparmio_extra_annuo_eur: float = 0.0,
) -> TCOResult:
    """Calcola il confronto finanziario Diesel vs EV su un orizzonte pluriennale.

    Stessa logica del modello Streamlit originale: due modalita' (leasing vs
    acquisto) che cambiano cosa entra nel CAPEX differenziale al tempo 0 e se
    un valore residuo dei veicoli entra nel cashflow terminale.

    e_home_kwh_g: energia ricaricata a casa del dipendente (ricarica ibrida
    domestica) — PRIMA OMESSA DAL CALCOLO, bug corretto: se il fabbisogno
    energetico reale della flotta include una quota domestica (spesso la
    maggioranza, quando hybrid_private_home_charging e' attivo), ignorarla
    fa apparire il costo energetico EV artificialmente basso, come se quella
    quota costasse zero. prezzo_energia_domestica_eur_kwh: se non specificato,
    usa lo stesso prezzo della ricarica privata aziendale (ragionevole come
    approssimazione, ma le tariffe domestiche reali possono differire — da
    personalizzare se il cliente ha un dato piu' preciso, es. se l'azienda
    rimborsa i dipendenti a una tariffa diversa dalla propria).
    """
    vc = vehicle_costs
    nv = max(0, n_veicoli)

    diesel_fuel_y = (fleet_km_day_total / diesel_km_l * diesel_eur_l) * GIORNI_ANNO
    prezzo_domestico = prezzo_energia_domestica_eur_kwh if prezzo_energia_domestica_eur_kwh is not None else prezzo_energia_privato_eur_kwh
    ev_energy_y = (
        e_int_kwh_g * prezzo_energia_privato_eur_kwh
        + e_ext_kwh_g * prezzo_energia_pubblico_eur_kwh
        + e_home_kwh_g * prezzo_domestico
    ) * GIORNI_ANNO + carburante_phev_annuo_eur   # benzina delle PHEV oltre la batteria
    ev_home_energy_y = e_home_kwh_g * prezzo_domestico * GIORNI_ANNO
    # IVA non detraibile su carburante ed energia (k_iva, come la chat) e km dell'anno oltre il
    # giorno tipo (uso dell'auto: weekend, trasferte), gia' con l'IVA
    diesel_fuel_y *= k_iva
    ev_energy_y = ev_energy_y * k_iva - risparmio_extra_annuo_eur
    ev_home_energy_y *= k_iva

    veh_mnt_diesel_y = vc.manutenzione_diesel_anno_eur * nv
    veh_mnt_ev_y = vc.manutenzione_ev_anno_eur * nv

    # Costi di gestione/logistica simmetrici: prima solo l'EV aveva un overhead conteggiato
    # (staff_ext_annuo_eur, gestione ricarica pubblica) mentre il diesel non aveva l'equivalente
    # (tempo/logistica rifornimento) — corretto qui.
    diesel_gestione_y = vc.costo_gestione_diesel_annuo_eur * nv
    diesel_restrizioni_y = vc.costo_restrizioni_diesel_annuo_eur * nv

    lease_diesel_y = vc.canone_diesel_mese_eur * 12 * nv
    lease_ev_y = vc.canone_ev_mese_eur * 12 * nv

    net_ev_price = max(0.0, vc.prezzo_acquisto_ev_eur - vc.incentivo_ev_eur)
    delta_vehicle_capex = nv * (net_ev_price - vc.prezzo_acquisto_diesel_eur)

    resid_diesel_h = (vc.valore_residuo_diesel_pct_5y / 100.0) ** (financial.orizzonte_anni / 5.0)
    resid_ev_h = (vc.valore_residuo_ev_pct_5y / 100.0) ** (financial.orizzonte_anni / 5.0)
    residual_diesel = nv * vc.prezzo_acquisto_diesel_eur * resid_diesel_h
    residual_ev = nv * net_ev_price * resid_ev_h
    residual_delta = residual_ev - residual_diesel

    is_leasing = financial.modalita == "leasing"

    if is_leasing:
        diesel_total_y = diesel_fuel_y + veh_mnt_diesel_y + lease_diesel_y + diesel_gestione_y + diesel_restrizioni_y
        ev_total_y = ev_energy_y + veh_mnt_ev_y + lease_ev_y + infra_om_annuo_eur + staff_ext_annuo_eur
        capex_delta0 = infra_capex_eur
        terminal_delta = 0.0
    else:
        diesel_total_y = diesel_fuel_y + veh_mnt_diesel_y + diesel_gestione_y + diesel_restrizioni_y
        ev_total_y = ev_energy_y + veh_mnt_ev_y + infra_om_annuo_eur + staff_ext_annuo_eur
        capex_delta0 = infra_capex_eur + delta_vehicle_capex
        terminal_delta = residual_delta

    annual_savings = diesel_total_y - ev_total_y  # positivo = EV migliore

    cfs = [-capex_delta0] + [annual_savings] * financial.orizzonte_anni
    if terminal_delta != 0.0:
        cfs[-1] += terminal_delta

    npv_val = _npv(financial.tasso_sconto, cfs)
    payback = _payback_year(cfs)

    if is_leasing:
        diesel_tco = diesel_total_y * financial.orizzonte_anni
        ev_tco = infra_capex_eur + ev_total_y * financial.orizzonte_anni
    else:
        diesel_tco = (nv * vc.prezzo_acquisto_diesel_eur) + diesel_total_y * financial.orizzonte_anni - residual_diesel
        ev_tco = (nv * net_ev_price) + infra_capex_eur + ev_total_y * financial.orizzonte_anni - residual_ev

    delta_tco = diesel_tco - ev_tco

    roi_net = ((sum(cfs[1:]) - cfs[0]) / abs(cfs[0]) * 100.0) if cfs[0] != 0 else 0.0
    bcr = (sum(max(0.0, x) for x in cfs[1:]) / abs(cfs[0])) if cfs[0] != 0 else 0.0

    reconciliation = [
        TCOReconciliationRow("Carburante Diesel (anno)", diesel_fuel_y, 0.0, diesel_fuel_y),
        TCOReconciliationRow("Energia EV interna+pubblica (anno)", 0.0, ev_energy_y - ev_home_energy_y, -(ev_energy_y - ev_home_energy_y)),
        TCOReconciliationRow("Energia EV domestica/ibrida (anno)", 0.0, ev_home_energy_y, -ev_home_energy_y),
        TCOReconciliationRow("Manutenzione veicoli (anno)", veh_mnt_diesel_y, veh_mnt_ev_y, veh_mnt_diesel_y - veh_mnt_ev_y),
        TCOReconciliationRow("O&M infrastruttura ricarica (anno)", 0.0, infra_om_annuo_eur, -infra_om_annuo_eur),
        TCOReconciliationRow("Gestione/logistica rifornimento (anno)", diesel_gestione_y, staff_ext_annuo_eur, diesel_gestione_y - staff_ext_annuo_eur),
        TCOReconciliationRow("Restrizioni diesel: ZTL/congestion charge (anno)", diesel_restrizioni_y, 0.0, diesel_restrizioni_y),
    ]
    if is_leasing:
        reconciliation.append(
            TCOReconciliationRow("Canoni veicoli (anno)", lease_diesel_y, lease_ev_y, lease_diesel_y - lease_ev_y)
        )
    reconciliation.append(
        TCOReconciliationRow("TOTALE OPEX annuo", diesel_total_y, ev_total_y, annual_savings)
    )

    cum = 0.0
    cashflow_cumulativo = []
    for cf in cfs:
        cum += cf
        cashflow_cumulativo.append(cum)
    cashflow_cumulativo_scontato = [
        sum(cfs[j] / ((1 + financial.tasso_sconto) ** j) for j in range(i + 1))
        for i in range(len(cfs))
    ]

    # Km di break-even: quanti km totali di flotta prima che il risparmio cumulato
    # superi l'investimento iniziale. Complementare al payback in anni — utile per
    # confrontare tecnologie diverse su flotte con volumi di km molto diversi.
    km_anno = fleet_km_day_total * GIORNI_ANNO
    if annual_savings > 0 and km_anno > 0:
        # km_breakeven = capex / (risparmio_per_km)
        risparmio_per_km = annual_savings / km_anno
        km_be = capex_delta0 / risparmio_per_km if risparmio_per_km > 0 else None
    else:
        km_be = None

    return TCOResult(
        risparmio_operativo_annuo_eur=annual_savings,
        capex_differenziale_t0_eur=capex_delta0,
        npv_eur=npv_val,
        payback_anni=payback,
        delta_tco_eur=delta_tco,
        roi_netto_pct=roi_net,
        benefit_cost_ratio=bcr,
        diesel_costo_annuo_eur=diesel_total_y,
        ev_costo_annuo_eur=ev_total_y,
        diesel_tco_totale_eur=diesel_tco,
        ev_tco_totale_eur=ev_tco,
        reconciliation=reconciliation,
        cashflow_annuo_eur=cfs,
        cashflow_cumulativo_eur=cashflow_cumulativo,
        cashflow_cumulativo_scontato_eur=cashflow_cumulativo_scontato,
        km_totali_per_anno=round(km_anno, 0),
        km_breakeven_ev_vs_diesel=round(km_be, 0) if km_be is not None else None,
    )


# ---------------------------------------------------------------------------
# ROI Ibrido plug-in — confronto a TRE colonne: Diesel puro / Ibrido / EV puro
# ---------------------------------------------------------------------------

from dataclasses import dataclass as _dc
from typing import Dict as _Dict

@_dc
class HybridROIResult:
    """Risultato del confronto finanziario a tre colonne per flotte ibride plug-in."""
    diesel_opex_annuo_eur: float
    ibrido_opex_annuo_eur: float
    ev_opex_annuo_eur: float
    risparmio_ibrido_vs_diesel_annuo_eur: float
    risparmio_ev_vs_diesel_annuo_eur: float
    ibrido_carburante_benzina_annuo_eur: float
    ibrido_energia_elettrica_annuo_eur: float
    ibrido_percentuale_elettrica: float
    roi_ibrido_pct: float
    roi_ev_pct: float
    payback_ibrido_anni: float
    payback_ev_anni: float
    # Km di break-even per tecnologia — quanti km totali prima che si ripaghi l'infrastruttura
    km_totali_per_anno: float
    km_breakeven_ibrido: Optional[float]   # None se mai raggiunto
    km_breakeven_ev: Optional[float]
    nota_probabilita_ricarica: str


def compute_hybrid_roi(
    n_veicoli: int,
    km_giornalieri_per_veicolo: float,
    autonomia_elettrica_km: float,
    consumo_elettrico_kwh_km: float,
    consumo_benzina_l100km: float,    # consumo benzina SPECIFICO di questo ibrido oltre l'autonomia
    consumo_benzina_diesel_l100km: float,  # consumo del diesel puro di confronto
    prezzo_benzina_eur_l: float = 1.85,
    prezzo_energia_kwh: float = 0.25,
    infra_capex_eur: float = 5000.0,
    infra_om_annuo_eur: float = 200.0,
    orizzonte_anni: int = 10,
    probabilita_ricarica: Optional[float] = None,
) -> HybridROIResult:
    """ROI a tre colonne per flotte ibride plug-in.

    Logica chiave:
    - km_elettrici = min(km_giornalieri, autonomia_elettrica_km) per veicolo per giorno
    - km_benzina = max(0, km_giornalieri - autonomia_elettrica_km)
    - Ibrido: paga elettricità per km_elettrici + benzina per km_benzina
    - Diesel puro: paga solo benzina per tutti i km
    - EV puro: paga solo elettricità per tutti i km

    probabilita_ricarica: se impostato (0-1), rappresenta la probabilità che il
    conducente effettivamente colleghi l'auto in azienda. Un ibrido con autonomia
    50 km e percorso giornaliero 30 km ha potenzialmente il 100% del percorso
    coperto dall'elettrico — MA se il conducente non ricarica, consuma benzina.
    Questo abbassa il risparmio reale rispetto all'ottimo teorico.
    """
    giorni_anno = GIORNI_ANNO
    km_tot_y = km_giornalieri_per_veicolo * n_veicoli * giorni_anno

    km_elettrici_g = min(km_giornalieri_per_veicolo, autonomia_elettrica_km)
    km_benzina_g = max(0.0, km_giornalieri_per_veicolo - autonomia_elettrica_km)
    pct_elettrica = km_elettrici_g / max(km_giornalieri_per_veicolo, 1.0)

    # Correzione per probabilità di ricarica effettiva:
    # Se p_ricarica < 1, una quota (1-p) dei km "elettrici" viene percorsa comunque
    # a benzina perché il veicolo non è stato caricato. Il motore di simulazione
    # calcola il fabbisogno teorico; il ROI deve riflettere il comportamento reale.
    p_ric = float(probabilita_ricarica) if probabilita_ricarica is not None else 1.0
    p_ric = max(0.0, min(1.0, p_ric))

    km_elettrici_g_eff = km_elettrici_g * p_ric        # effettivamente caricati
    km_benzina_g_extra = km_elettrici_g * (1.0 - p_ric) # non caricati → benzina

    # Costi ibrido per anno per flotta
    costo_el_y = km_elettrici_g_eff * consumo_elettrico_kwh_km * prezzo_energia_kwh * n_veicoli * giorni_anno
    costo_benz_ibrido_y = (km_benzina_g + km_benzina_g_extra) * (consumo_benzina_l100km / 100.0) * prezzo_benzina_eur_l * n_veicoli * giorni_anno
    ibrido_opex_y = costo_el_y + costo_benz_ibrido_y + infra_om_annuo_eur

    # Costi diesel puro per anno per flotta
    diesel_opex_y = km_giornalieri_per_veicolo * n_veicoli * giorni_anno * (consumo_benzina_diesel_l100km / 100.0) * prezzo_benzina_eur_l

    # Costi EV puro per anno per flotta
    ev_opex_y = km_giornalieri_per_veicolo * n_veicoli * giorni_anno * consumo_elettrico_kwh_km * prezzo_energia_kwh + infra_om_annuo_eur

    risp_ibrido_y = diesel_opex_y - ibrido_opex_y
    risp_ev_y = diesel_opex_y - ev_opex_y

    # Payback e ROI semplice sull'investimento infrastruttura
    def _payback(risparmio_y: float, capex: float) -> float:
        if risparmio_y <= 0:
            return float("inf")
        return capex / risparmio_y

    def _roi(risparmio_y: float, capex: float, anni: int) -> float:
        if capex <= 0:
            return float("inf")
        return (risparmio_y * anni - capex) / capex * 100.0

    payback_ib = _payback(risp_ibrido_y, infra_capex_eur)
    payback_ev = _payback(risp_ev_y, infra_capex_eur)
    roi_ib = _roi(risp_ibrido_y, infra_capex_eur, orizzonte_anni)
    roi_ev = _roi(risp_ev_y, infra_capex_eur, orizzonte_anni)

    # Nota contestuale sulla probabilità di ricarica
    if p_ric < 1.0:
        quota_non_ric = round((1.0 - p_ric) * pct_elettrica * 100, 1)
        nota = (
            f"Probabilità di ricarica impostata al {p_ric*100:.0f}%: circa il {quota_non_ric:.1f}% "
            f"dei km teoricamente elettrici viene comunque percorso a benzina. "
            f"Il risparmio reale è quindi inferiore a quello ottimale ({round(risp_ibrido_y/(1-((1-p_ric)*pct_elettrica*(1-consumo_benzina_l100km/consumo_benzina_diesel_l100km))),0):.0f} €/anno teorici)."
        )
    elif pct_elettrica < 1.0:
        nota = (
            f"Il {round(pct_elettrica*100,1)}% del percorso giornaliero è coperto dall'autonomia elettrica. "
            f"Il restante {round((1-pct_elettrica)*100,1)}% rimane a benzina anche con ricarica completa. "
            f"Verificare che il driver ricarichi effettivamente ogni giorno per realizzare questo risparmio."
        )
    else:
        nota = (
            f"L'autonomia elettrica ({autonomia_elettrica_km:.0f} km) copre l'intero percorso giornaliero "
            f"({km_giornalieri_per_veicolo:.0f} km). Se ricaricato ogni giorno, questo ibrido si comporta "
            f"come un EV puro per questo uso specifico."
        )

    km_tot_anno = km_giornalieri_per_veicolo * n_veicoli * giorni_anno

    def _km_be(risparmio_y: float, capex: float) -> Optional[float]:
        if risparmio_y <= 0 or km_tot_anno <= 0:
            return None
        riskm = risparmio_y / km_tot_anno
        return round(capex / riskm, 0) if riskm > 0 else None

    return HybridROIResult(
        diesel_opex_annuo_eur=round(diesel_opex_y, 2),
        ibrido_opex_annuo_eur=round(ibrido_opex_y, 2),
        ev_opex_annuo_eur=round(ev_opex_y, 2),
        risparmio_ibrido_vs_diesel_annuo_eur=round(risp_ibrido_y, 2),
        risparmio_ev_vs_diesel_annuo_eur=round(risp_ev_y, 2),
        ibrido_carburante_benzina_annuo_eur=round(costo_benz_ibrido_y, 2),
        ibrido_energia_elettrica_annuo_eur=round(costo_el_y, 2),
        ibrido_percentuale_elettrica=round(pct_elettrica * p_ric * 100, 1),
        roi_ibrido_pct=round(roi_ib, 1),
        roi_ev_pct=round(roi_ev, 1),
        payback_ibrido_anni=round(payback_ib, 2),
        payback_ev_anni=round(payback_ev, 2),
        km_totali_per_anno=round(km_tot_anno, 0),
        km_breakeven_ibrido=_km_be(risp_ibrido_y, infra_capex_eur),
        km_breakeven_ev=_km_be(risp_ev_y, infra_capex_eur),
        nota_probabilita_ricarica=nota,
    )
