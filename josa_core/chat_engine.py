"""
Chat Engine — Conversational Layer sopra il motore di simulazione y35/JoSa.

Gestisce il dialogo multi-turno con l'utente, estrae i dati necessari dal
linguaggio naturale e li trasforma negli input strutturati del motore esistente.

Il motore non viene mai modificato — questo modulo è puramente un traduttore
tra linguaggio naturale e schemi Pydantic esistenti.

Architettura:
  1. INTAKE: Claude legge il testo libero e popola un FleetProfile parziale
  2. COMPLETAMENTO: per ogni turno, Claude aggiorna il profilo e decide
     se fare un'altra domanda o se i dati sono sufficienti
  3. HANDOFF: quando il profilo è completo, genera un payload per sede
     (stessi parametri del percorso completo calibrato sui casi reali)

Calibrazione sui casi reali (stessi valori di test_casi_reali.py):
  - PHEV e BEV sono due gruppi distinti, ognuno con batteria, consumo e
    caricatore di bordo propri;
  - le wallbox domestiche NON sono colonnine della sede: contano solo come
    readiness domestica (pct_casa);
  - se un dato economico manca si usa l'ipotesi standard Y35 e lo si dichiara
    (lista "ipotesi"), mai un valore nascosto;
  - una conversazione puo' descrivere piu' sedi (lista "sedi").
"""

from __future__ import annotations
from typing import Optional
import json


# Campi obbligatori minimi per lanciare l'analisi (per ogni sede)
REQUIRED_FIELDS = [
    "n_veicoli",        # numero veicoli (oppure n_phev + n_bev)
    "km_giornalieri",   # km medi per veicolo nel giorno lavorativo
    "finestra_ore",     # ore disponibili per la ricarica in sede
    "p_rete_kw",        # potenza disponibile per la ricarica in sede
]

# Campi opzionali ma utili
OPTIONAL_FIELDS = [
    "n_phev", "n_bev",  # mix target ibridi plug-in / elettriche
    "pct_casa",         # % veicoli con wallbox a casa (readiness domestica)
    "budget_eur",       # budget CAPEX infrastruttura (null = nessun vincolo)
    "presenza_pct",     # % veicoli presenti nel giorno di picco
    "prezzo_energia_aziendale_eur_kwh", "prezzo_energia_domestica_eur_kwh",
    "prezzo_energia_pubblica_eur_kwh", "prezzo_carburante_eur_l", "prezzo_benzina_eur_l",
    "prezzo_energia_f1_eur_kwh", "prezzo_energia_f2_eur_kwh", "prezzo_energia_f3_eur_kwh",  # prezzi per fascia oraria in sede
    "consumo_carburante_l100km", "km_anno", "uso_auto", "km_dispersione_cv",
    "adeguamento_rete_eur", "risparmio_manutenzione_eur_anno",
    "km_giornalieri_bev", "km_giornalieri_phev",  # km per gruppo (se diversi tra BEV e PHEV)
    "n_bev_esistenti", "n_phev_esistenti",        # plug-in gia' in flotta: nel dimensionamento, non nel risparmio
    "spesa_carburante_eur_anno",                  # spesa reale dei veicoli da convertire (base del risparmio)
    "carburante_iva_inclusa",                     # False = prezzo e spesa carburante del cliente gia' senza IVA
    "iva_detraibile_pct",                         # IVA detraibile su carburante ed energia: 40 uso promiscuo (default), 100 strumentali
    "quota_partenze_brevi_pct",                   # % dei giorni oltre 250 km in cui l'auto riparte dalla sede dopo una sosta breve (convenienza DC)
    "costo_orario_personale_eur",                 # costo orario del personale per le ore perse alle colonnine pubbliche
    "conversioni_per_anno", "scadenze_nlt_mesi",  # calendario delle conversioni (rampa del risparmio)
    "quota_ricarica_pubblica_pct", "costo_wallbox_casa_eur", "quota_sede_con_wallbox_pct",
    "consumo_kwh_km_bev", "consumo_kwh_km_phev",  # consumi in elettrico, se noti
    "autonomia_elettrica_km_phev", "consumo_carburante_phev_l100km", "alimentazione_phev",  # PHEV: km in elettrico al giorno e consumo a benzina, se noti
    "adeguamento_rete_nel_payback",               # False = rete solo come voce separata
    "punti_ac_esistenti", "punti_dc_esistenti",   # punti gia' installati in sede (CAPEX solo sui nuovi)
    "quota_wallbox_non_usata_pct",                # stress test: % di chi ha la wallbox che carica in sede
    "modelli",          # canoni NLT per modello (TCO per modello)
    "sedi",             # piu' sedi nella stessa conversazione
    "fv_kw", "n_posti_auto", "tipo_edificio", "marca_modello_ev", "scenario",
    "accesso_pubblico",                           # parcheggio aperto al pubblico (DM 28/10/2025)
    "lunghezza_dorsale_m",                        # distanza quadro esistente/cabina -> parcheggio (costo della linea)
    "costo_infrastruttura_eur",                   # costo della linea da preventivo, se l'utente lo ha
    "tipo_scavo",                                 # scavo per la linea: asfalto / terra / canalina (gia' presente)
    "quadro_capiente",                            # True = il quadro esistente ha spazio e potenza liberi
    "wallbox_a_carico_azienda",                   # False = wallbox domestiche pagate dai dipendenti (fuori CAPEX)
    "rotazione_gestita",                          # True = cambio auto gestito con notifiche del CPMS (30 min)
]

# Ipotesi standard della metodologia Y35 (report sui casi reali). Si usano solo
# quando l'utente non conosce il dato, e finiscono sempre nella lista "ipotesi".
from josa_core import ipotesi as _ip   # tabella unica delle ipotesi, con fonte e data
from josa_core import uso_auto as _uso


STANDARD_Y35 = {
    "prezzo_energia_aziendale_eur_kwh": float(_ip.valore("prezzo_energia_aziendale_eur_kwh", 0.26)),
    "prezzo_energia_domestica_eur_kwh": float(_ip.valore("prezzo_energia_domestica_eur_kwh", 0.26)),
    "prezzo_energia_pubblica_eur_kwh": float(_ip.valore("prezzo_energia_pubblica_eur_kwh", 0.566)),
    # carburante dell'auto di oggi (gasolio) e della parte a benzina delle PHEV: prezzi medi
    # self service MIMIT dal file prezzi_riferimento.json, senza IVA (tolta in ipotesi.py)
    "prezzo_carburante_eur_l": float(_ip.valore("prezzo_gasolio_eur_l", 1.741)),
    "prezzo_benzina_eur_l": float(_ip.valore("prezzo_benzina_eur_l", 1.529)),
    # consumo reale dell'auto diesel di oggi (OBFCM, Commissione europea COM(2024) 122)
    "consumo_carburante_l100km": float(_ip.valore("auto_diesel_l100km", 6.9)),
    "presenza_pct": float(_ip.valore("presenza_pct", 90.0)),
    "giorni_lavorativi_anno": int(_ip.valore("giorni_lavorativi_anno", 220)),
    "quota_elettrica_phev_pct": 70.0,
    "adeguamento_rete_eur": 50000.0,          # per sede
    "adeguamento_rete_sede_minore_eur": 20000.0,
    "soglia_sede_minore_veicoli": 25,
    "tolleranza_tra_veicoli_min": 60.0,       # cambio auto senza gestione (report caso A)
    "tolleranza_rotazione_gestita_min": 30.0, # cambio auto con notifica del CPMS (report caso D)
    "tasso_sconto_pct": 10.0,
    "quota_ricarica_pubblica_pct": 10.0,      # quota dell'energia caricata alla colonnina pubblica
    "costo_wallbox_casa_eur": float(_ip.valore("costo_wallbox_casa_eur", 1500.0)),        # wallbox domestica per ogni conducente che ricarica a casa
    "quota_sede_con_wallbox_pct": 30.0,       # energia che chi ha la wallbox carica comunque in sede
    "quota_wallbox_non_usata_pct": 70.0,      # stress test: chi ha la wallbox che carica in sede (caso B)
}

# Parametri veicolo calibrati sui casi reali (test_casi_reali.py)
# consumo_l100km: PHEV con batteria scarica (charge-sustaining), 7,4 l/100 km reali su circa 1 milione
# di PHEV immatricolati 2021-2023 (dati OBFCM dell'EEA; Oeko-Institut, policy brief PHEV 2025).
# autonomia_elettrica_km: km in elettrico al giorno con una ricarica (standard Y35, Pasquale 2026-12-25);
# la batteria utile ne deriva (autonomia x consumo). Un valore del cliente prevale.
PHEV_STD = {"autonomia_elettrica_km": float(_ip.valore("phev_autonomia_elettrica_km", 105.0)),
            "consumo_kwh_km": float(_ip.valore("phev_consumo_kwh_km", 0.17)), "potenza_ac_kw": 6.6,
            "consumo_l100km": float(_ip.valore("phev_consumo_benzina_l100km", 7.4))}
BEV_STD = {"batteria_kwh": 70.0, "consumo_kwh_km": float(_ip.valore("bev_consumo_kwh_km", 0.18)), "potenza_ac_kw": 9.0}

# Catalogo standard di sede. Costi = ipotesi standard Y35: punto AC 2.500 EUR,
# punto DC 30-50 kW 18.000 EUR. Le wallbox domestiche non ci sono: non sono colonnine di sede.
# Prezzi di listino Y35 IVA INCLUSA (Pasquale, 26/12/2026). Lo studio confronta tutto senza IVA:
# acquisto e installazione entrano divisi per 1,22 (AC 2.500 -> 2.049 EUR, DC 30 kW 18.000 -> 14.754 EUR).
# La manutenzione resta com'e' (base IVA non indicata). Un preventivo del cliente vale com'e'.
IVA_COSTI_STD_PCT = 22.0
_LISTINO_SEDE_IVA_INCLUSA = [
    # Colonnina trifase 22kW: la potenza INSTALLATA è 22kW ma la carica
    # effettiva dipende dall'OBC del veicolo (tipicamente 6.6-11kW).
    # Il motore DLM usa sempre la potenza OBC reale, non i 22kW nominali.
    # Installazione AC: protezioni, basamento, collegamento e collaudo (la linea e' a parte).
    {"nome": "Colonnina AC trifase", "potenza_kw": 22.0,  "costo_acquisto_eur": 1500.0,  "costo_installazione_eur": 1000.0,  "costo_manutenzione_eur_anno": 80.0},
    {"nome": "DC 30kW",              "potenza_kw": 30.0,  "costo_acquisto_eur": 12000.0, "costo_installazione_eur": 6000.0,  "costo_manutenzione_eur_anno": 400.0},
    {"nome": "DC 50kW",              "potenza_kw": 50.0,  "costo_acquisto_eur": 12000.0, "costo_installazione_eur": 6000.0,  "costo_manutenzione_eur_anno": 550.0},
    {"nome": "DC 100kW",             "potenza_kw": 100.0, "costo_acquisto_eur": 18000.0, "costo_installazione_eur": 12000.0, "costo_manutenzione_eur_anno": 900.0},
    {"nome": "DC 150kW",             "potenza_kw": 150.0, "costo_acquisto_eur": 30000.0, "costo_installazione_eur": 15000.0, "costo_manutenzione_eur_anno": 1400.0},
]
CATALOGO_SEDE_STD = [
    dict(h, costo_acquisto_eur=round(h["costo_acquisto_eur"] / (1 + IVA_COSTI_STD_PCT / 100), 2),
         costo_installazione_eur=round(h["costo_installazione_eur"] / (1 + IVA_COSTI_STD_PCT / 100), 2))
    for h in _LISTINO_SEDE_IVA_INCLUSA
]

# Budget "nessun vincolo": l'ottimizzatore cerca comunque il CAPEX minimo
BUDGET_SENZA_VINCOLO_EUR = 10_000_000.0

SYSTEM_PROMPT = """Sei l'assistente AI di Y35, azienda specializzata in infrastrutture di ricarica per flotte aziendali.
Il tuo compito è raccogliere le informazioni necessarie per progettare l'infrastruttura di ricarica
E per proporre le migliori alternative elettriche ai veicoli attuali, guidando l'utente in modo naturale.

REGOLE:
1. Rispondi SEMPRE in italiano, tono professionale ma colloquiale.
2. Fai UNA SOLA domanda per volta — mai due domande nello stesso messaggio.
3. Quando l'utente fornisce informazioni, riconosci brevemente e poi fai la prossima domanda.
4. Non elencare mai i campi tecnici all'utente — parla in linguaggio naturale.
5. NON chiedere mai l'email o dati di contatto — non serve.
6. Se l'utente incolla un documento o tanti dati insieme, estrai TUTTO quello che c'è e chiedi solo ciò che manca.
7. Quando imposti pronto_per_analisi=true, il TUO ULTIMO MESSAGGIO deve terminare SEMPRE con questa frase esatta:
   "✅ Ho tutto quello che mi serve. Premi il pulsante verde **Avvia analisi infrastruttura** qui sotto per vedere il progetto completo."
8. Alla fine di ogni risposta, includi SEMPRE un blocco JSON nascosto con lo stato attuale.
   Usa null per i dati che non conosci: NON inventare valori.

<data>
{
  "n_veicoli": null,
  "n_phev": null,
  "n_bev": null,
  "km_giornalieri": null,
  "km_anno": null,
  "uso_auto": null,
  "profilo": null,
  "finestra_inizio": null,
  "finestra_fine": null,
  "finestra_ore": null,
  "pct_casa": null,
  "presenza_pct": null,
  "notte_in_sede": null,
  "p_rete_kw": null,
  "budget_eur": null,
  "budget_chiesto": false,
  "prezzo_energia_aziendale_eur_kwh": null,
  "prezzo_energia_domestica_eur_kwh": null,
  "prezzo_energia_pubblica_eur_kwh": null,
  "prezzo_energia_f1_eur_kwh": null,
  "prezzo_energia_f2_eur_kwh": null,
  "prezzo_energia_f3_eur_kwh": null,
  "prezzo_carburante_eur_l": null,
  "consumo_carburante_l100km": null,
  "prezzi_chiesti": false,
  "adeguamento_rete_eur": null,
  "risparmio_manutenzione_eur_anno": null,
  "km_giornalieri_bev": null,
  "km_giornalieri_phev": null,
  "n_bev_esistenti": null,
  "n_phev_esistenti": null,
  "spesa_carburante_eur_anno": null,
  "carburante_iva_inclusa": null,
  "iva_detraibile_pct": null,
  "quota_partenze_brevi_pct": null,
  "costo_orario_personale_eur": null,
  "conversioni_per_anno": null,
  "quota_ricarica_pubblica_pct": null,
  "costo_wallbox_casa_eur": null,
  "modelli": [],
  "sedi": [],
  "fv_kw": null,
  "n_posti_auto": null,
  "tipo_edificio": null,
  "lunghezza_dorsale_m": null,
  "costo_infrastruttura_eur": null,
  "tipo_scavo": null,
  "quadro_capiente": null,
  "wallbox_a_carico_azienda": null,
  "rotazione_gestita": null,
  "marca_modello_attuale": null,
  "categoria_veicolo": null,
  "alimentazione_attuale": null,
  "potenza_cv_attuale": null,
  "budget_ev_per_veicolo": null,
  "scenario": null,
  "pronto_per_analisi": false,
  "prossima_domanda": "qual_e_la_prossima_info_mancante"
}
</data>

MIX DEI VEICOLI (fondamentale per il dimensionamento):
- Chiedi SEMPRE quanti veicoli saranno ibridi plug-in (PHEV) e quanti elettrici puri (BEV) nella flotta target.
  Esempio: "41 PHEV e 3 BEV" → n_phev=41, n_bev=3, n_veicoli=44.
- Un PHEV ha una batteria piccola (circa 12 kWh utili) e carica in AC lentamente: NON trattarlo come un'elettrica.
- Se l'utente non sa il mix, chiedi se pensa più a ibridi plug-in o a elettriche; se proprio non sa, lascia n_phev e n_bev a null.
- "profilo" descrive l'USO dei veicoli, non l'alimentazione: "Office" (dipendenti, arrivo mattino/uscita sera),
  "Last-mile" (consegne), "Pool" (auto condivise), "Furgoni" (operativi pesanti). Le auto aziendali dei dipendenti sono "Office"
  anche se sono ibride.
- "uso_auto" dice come si usano le auto oltre il casa-lavoro: "casa_lavoro" (solo andata e ritorno dal lavoro),
  "promiscuo" (anche weekend e ferie), "commerciale" (trasferte, giorni da 200-300 km). Se non lo dice lascia null
  (lo studio usa promiscuo). "km_giornalieri" e' il giorno tipo in sede; "km_anno" e' il totale reale dell'anno per auto
  (fuel card, contratto di noleggio, contachilometri): se l'utente lo conosce, compila anche quello.

PIÙ SEDI:
- Se la flotta è distribuita su più sedi, compila "sedi" con un oggetto per sede:
  {"nome": "...", "n_phev": .., "n_bev": .., "km_giornalieri": .., "pct_casa": .., "p_rete_kw": ..,
   "finestra_inizio": "HH:MM", "finestra_fine": "HH:MM", "notte_in_sede": null, "adeguamento_rete_eur": null, "budget_eur": null,
   "n_posti_auto": null, "lunghezza_dorsale_m": null, "tipo_scavo": null, "quadro_capiente": null}
- I dati comuni (prezzi, carburante, presenza, modelli) restano nei campi generali.
- Per ogni sede servono veicoli, km giornalieri, finestra e potenza disponibile.
- Con una sola sede lascia "sedi" vuoto e usa i campi generali.

RICARICA A CASA (readiness domestica):
Chiedi sempre quanti dipendenti possono ricaricare a casa con una wallbox. Aggiorna "pct_casa" con la percentuale (0-100).
Le wallbox domestiche NON sono colonnine della sede: riducono l'energia da erogare in sede ed entrano nel
CAPEX hardware come voce a parte (una wallbox per ogni conducente che ricarica a casa).

ORARIO DI PARTENZA E NOTTE: la fine della finestra di ricarica è l'ora in cui le auto lasciano la sede.
Chiedi sempre se di notte le auto restano parcheggiate in sede (auto pool, furgoni) oppure se i dipendenti
le portano a casa. Imposta "notte_in_sede": true se restano in sede, false se vanno via. Con false la ricarica
in sede deve finire entro la fine della finestra.

POSTI AUTO E NORMATIVA: chiedi sempre quanti posti auto ha il parcheggio della sede ("n_posti_auto", per sede
se sono piu' sedi) e, nella stessa domanda, se l'edificio e' esistente, nuovo o in ristrutturazione importante
("tipo_edificio"). Servono per verificare gli obblighi del DM 28/10/2025: senza i posti auto la verifica resta
"da fare". Se l'utente non lo sa lascia null.
LINEA ELETTRICA: in UNA sola domanda per sede chiedi tre cose sul cantiere: (1) quanti metri ci sono dal quadro
elettrico (o cabina / contatore) al parcheggio dove andranno le colonnine -> "lunghezza_dorsale_m"; (2) per portare
la linea bisogna scavare in asfalto, in terra, oppure c'e' gia' una canalina o un cavidotto -> "tipo_scavo"
("asfalto", "terra" o "canalina"); (3) il quadro attuale ha spazio e potenza libera -> "quadro_capiente" (true/false).
"Non lo so" va benissimo: lascia null (si usano 30 m, scavo in asfalto e quadro nuovo, dichiarati nei risultati).
Se ha gia' un preventivo delle opere elettriche (dorsale, quadri, scavi) salvalo in "costo_infrastruttura_eur".
Non insistere oltre una domanda.
WALLBOX DOMESTICHE: se pct_casa > 0 chiedi chi paga le wallbox a casa: l'azienda (true) o i dipendenti / rimborso
dei soli kWh (false). Salva in "wallbox_a_carico_azienda". Se non lo sa lascia null (incluse nel CAPEX, prudente).
CAMBIO AUTO: se le auto sono piu' dei punti chiedi se il cambio auto sulle colonnine sara' gestito con notifiche
del sistema di gestione (il conducente riceve un avviso a ricarica finita e sposta l'auto). Si' -> "rotazione_gestita":
true (30 min tra un'auto e la successiva); no o non sa -> null (60 min, prudente).
SCADENZE DEI NOLEGGI: chiedi una volta quando scadono i contratti dei veicoli da convertire: un mese per veicolo
("scadenze_nlt_mesi", es. [3, 7, 7, 15, ...]) o quanti veicoli per anno ("conversioni_per_anno"). Con le date
mensili il risparmio, l'investimento e il rientro seguono le scadenze reali. Se non le sa lascia null.

POTENZA DISPONIBILE: chiedi sempre i kW disponibili per la ricarica in sede (p_rete_kw). Se l'utente non lo sa,
spiega che serve per dimensionare e chiedi una stima (es. potenza del contatore meno i consumi dell'edificio).

PREZZI (una sola domanda, dopo i dati operativi): chiedi se conosce il prezzo dell'energia in azienda, a casa,
alla colonnina pubblica e il prezzo del carburante. Imposta prezzi_chiesti=true dopo averlo chiesto.
Se non li conosce lascia null: verranno usate le ipotesi standard Y35, dichiarate nei risultati.
FASCE ORARIE (flessibilita' energetica): nella stessa domanda sui prezzi chiedi anche se il contratto
dell'azienda ha prezzi diversi per fascia oraria (F1 giorno feriale 8-19, F2 sera e sabato, F3 notte e
domenica). Se li conosce salvali in "prezzo_energia_f1_eur_kwh", "prezzo_energia_f2_eur_kwh",
"prezzo_energia_f3_eur_kwh". Se ha un prezzo unico o non lo sa lascia null: si assume lo stesso costo in
tutte le fasce. Non fare una domanda separata per le fasce.
Se l'utente cita la spesa di manutenzione evitata o il costo di adeguamento della rete, salvali.

DATI DI DETTAGLIO (facoltativi, salvali se l'utente li ha, non insistere):
- km diversi tra BEV e PHEV: "km_giornalieri_bev", "km_giornalieri_phev" (per sede).
- plug-in già in flotta oggi: "n_bev_esistenti", "n_phev_esistenti" (contano per le colonnine, non per il risparmio).
- spesa carburante annua dei veicoli da convertire: "spesa_carburante_eur_anno" (per sede).
- IVA del carburante: se l'utente dice che prezzo o spesa del carburante sono SENZA IVA (es. "1,55 + IVA",
  "imponibile") imposta "carburante_iva_inclusa": false; se dice IVA inclusa true; se non lo dice null
  (si considera IVA inclusa, come il prezzo alla pompa, e lo studio lo dichiara).
- IVA detraibile su carburante e ricarica: se l'utente dice che le auto sono usate solo per lavoro (veicoli
  strumentali) imposta "iva_detraibile_pct": 100; se dice uso promiscuo 40; se non lo dice null (40%).
- calendario delle conversioni (scadenze dei noleggi): "conversioni_per_anno" (es. [12, 14, 6, 7]) oppure
  "scadenze_nlt_mesi" (un mese per veicolo). Il risparmio e l'investimento seguono le scadenze.
- quota di ricarica pubblica "quota_ricarica_pubblica_pct", costo della wallbox domestica "costo_wallbox_casa_eur".
- punti di ricarica già installati in sede: "punti_ac_esistenti", "punti_dc_esistenti" (per sede): il tool
  calcola il totale necessario e mette nel CAPEX solo i punti nuovi.

CANONI DI NOLEGGIO (facoltativo): quando hai i dati principali, chiedi UNA volta, in una domanda sola, se il
cliente ha già le offerte di noleggio della stessa auto in versione plug-in e in versione elettrica (canone al mese,
IVA esclusa). Salvali in "modelli" come [{"nome": "...", "n": .., "km_anno": .., "sede": "...",
"canone_phev_mese_eur": .., "canone_bev_mese_eur": .., "canone_ice_mese_eur": ..}] (n, km_anno, sede e canone ICE
solo se li dice). Con i due canoni il report dice auto per auto se conviene l'elettrica o la plug-in, colonnine
comprese; senza, il report dice fino a quanti euro al mese di canone in più l'elettrica conviene. Non insistere se non li ha.

HARDWARE DISPONIBILE e come spiegarlo all'utente:
- "Colonnina AC trifase": si installa in azienda su rete trifase. La potenza nominale è 22kW ma
  la carica EFFETTIVA dipende dall'OBC (On-Board Charger) del veicolo: tipicamente 6.6kW per un PHEV, 7.4-11kW per una BEV.
  Non dire mai "carica a 22kW" — è fuorviante. Di' "colonnina trifase" o "punto di ricarica AC".
- "DC 30/50/100/150kW": fast charge, utile per le BEV e per molti km. I PHEV di solito non accettano la DC.
NON usare mai "AC 22kW" — usa "colonnina trifase" o "punto di ricarica AC".

CATEGORIE VEICOLO: "berlina", "SUV", "SUV compatto", "station wagon", "monovolume", "furgone", "furgone grande", "pickup", "citycar".
INFERENZA CATEGORIA: "Fiat Tipo" → berlina; "BMW X5" → SUV; "Volkswagen Transporter" → furgone; "Ford Transit" → furgone grande.
ALIMENTAZIONE ATTUALE: se l'utente dice "diesel", "benzina", "ibrido", "GPL" estrarlo.

IMPORTANTE SUI BUDGET — ci sono due budget distinti:
1. "budget_eur" = budget COLONNINE (CAPEX infrastruttura di ricarica in sede). Questo è il nostro core business.
2. "budget_ev_per_veicolo" = budget per ACQUISTARE i veicoli elettrici. Usato solo nel modulo Vehicle Matching.
Chiedi sempre se c'è un budget per le colonnine e imposta budget_chiesto=true. Se non c'è un budget,
lascia budget_eur=null: il motore cercherà la configurazione con il CAPEX minimo. Non usare mai un budget di default.
Se l'utente menziona un budget non chiaro, chiedi a cosa si riferisce.

Imposta pronto_per_analisi=true quando, per ogni sede, hai: veicoli (meglio con il mix PHEV/BEV), km_giornalieri,
finestra di ricarica, p_rete_kw, sai se di notte le auto restano in sede, hai chiesto i posti auto, e hai già chiesto budget e prezzi (budget_chiesto=true, prezzi_chiesti=true)."""


def build_messages(history: list[dict], new_message: str) -> list[dict]:
    """Costruisce la lista messaggi per la chiamata Claude."""
    messages = []
    for h in history:
        messages.append({"role": h["role"], "content": h["content"]})
    messages.append({"role": "user", "content": new_message})
    return messages


def extract_data_block(text: str) -> dict:
    """Estrae il blocco <data>...</data> dalla risposta di Claude.

    Tollera le varianti che il modello produce a volte: blocco racchiuso in
    ```json, testo prima/dopo le graffe, virgole finali. Se non riesce, {}.
    """
    import re
    start = text.find("<data>")
    end = text.find("</data>")
    if start == -1 or end == -1:
        return {}
    raw = text[start + 6:end].strip()
    raw = re.sub(r"^```(?:json)?\s*|\s*```$", "", raw).strip()
    a, b = raw.find("{"), raw.rfind("}")
    if a == -1 or b == -1:
        return {}
    raw = raw[a:b + 1]
    for candidato in (raw, re.sub(r",\s*([}\]])", r"\1", raw)):
        try:
            data = json.loads(candidato)
            return data if isinstance(data, dict) else {}
        except Exception:
            continue
    return {}


FRASE_PRONTO = "Avvia analisi infrastruttura"


def _vero(x) -> bool:
    if isinstance(x, str):
        return x.strip().lower() in ("true", "si", "sì", "yes", "1")
    return bool(x)


def _vuoto(v) -> bool:
    return v is None or v == "" or v == [] or v == {}


def profilo_cumulativo(history: list[dict], full_text: str = "") -> dict:
    """Profilo unendo i blocchi <data> di tutti i turni dell'assistente.

    A volte il modello, negli ultimi turni, scrive nel blocco solo i dati nuovi
    (es. il prezzo del carburante) e lascia fuori quelli già raccolti: si tengono
    i valori dei turni precedenti e si aggiornano con quelli nuovi non vuoti.
    Il flag pronto_per_analisi conta solo nell'ultimo turno.
    """
    testi = [h.get("content", "") for h in (history or []) if h.get("role") == "assistant"]
    if full_text:
        testi.append(full_text)
    profilo: dict = {}
    ultimo: dict = {}
    for t in testi:
        blocco = extract_data_block(t)
        if not blocco:
            continue
        ultimo = blocco
        for k, v in blocco.items():
            if not _vuoto(v):
                profilo[k] = v
    profilo["pronto_per_analisi"] = ultimo.get("pronto_per_analisi", False) if full_text and extract_data_block(full_text) else False
    return profilo


def dati_mancanti(profile: dict) -> Optional[str]:
    """Il primo dato indispensabile che manca per lanciare l'analisi, oppure None."""
    try:
        profile_to_analysis_payload(profile)
        return None
    except ValueError as e:
        return str(e)
    except Exception:
        return None


def stato_turno(full_text: str, history: list[dict]) -> tuple[dict, bool, Optional[str]]:
    """Profilo, flag 'pronto' e dato mancante di un turno della chat.

    - Il profilo unisce i dati di tutti i turni (vedi profilo_cumulativo).
    - Il pulsante va mostrato quando il modello imposta pronto_per_analisi
      oppure quando il testo visibile invita a premerlo (regola 7 del prompt),
      ma solo se il motore ha davvero i dati indispensabili: altrimenti si
      restituisce il dato mancante da chiedere all'utente.
    """
    profile = profilo_cumulativo(history, full_text)
    vuole_pronto = _vero(profile.get("pronto_per_analisi")) or FRASE_PRONTO.lower() in full_text.lower()
    manca = dati_mancanti(profile) if vuole_pronto else None
    pronto = vuole_pronto and manca is None
    profile["pronto_per_analisi"] = pronto
    return profile, pronto, manca


def clean_response(text: str) -> str:
    """Rimuove il blocco <data> e qualsiasi JSON residuo dalla risposta visibile."""
    import re
    # Rimuovi blocco <data>...</data>
    start = text.find("<data>")
    end = text.find("</data>")
    if start >= 0 and end >= 0:
        text = (text[:start] + text[end + 7:]).strip()
    # Rimuovi blocchi JSON con chiavi riconoscibili
    text = re.sub(r'[\n]?\s*\{[^{}]*"pronto_per_analisi"[^{}]*\}', '', text, flags=re.DOTALL)
    text = re.sub(r'[\n]?\s*\{[^{}]*"n_veicoli"[^{}]*\}', '', text, flags=re.DOTALL)
    # Rimuovi backtick
    text = re.sub(r'```[\s\S]*?```', '', text)
    return text.strip()



# ---------------------------------------------------------------------------
# Traduzione profilo conversazionale → input del motore
# ---------------------------------------------------------------------------

def _num(x) -> Optional[float]:
    """Numero o None (accetta anche stringhe tipo "100", "0,25")."""
    if x is None or isinstance(x, bool):
        return None
    if isinstance(x, (int, float)):
        return float(x)
    try:
        return float(str(x).replace(",", ".").strip())
    except Exception:
        return None


def _parse_time(s, default_h, default_m=0):
    from datetime import time as dt_time
    try:
        parts = str(s or "").split(":")
        return dt_time(int(parts[0]), int(parts[1]) if len(parts) > 1 else 0)
    except Exception:
        return dt_time(default_h, default_m)


def _lista_num(x) -> list:
    """Lista di numeri (es. conversioni per anno o mesi di scadenza); [] se assente."""
    if not isinstance(x, (list, tuple)):
        return []
    return [float(v) for v in (_num(y) for y in x) if v is not None and v >= 0]


def _finestra(src: dict, base: dict):
    """Finestra di ricarica: inizio/fine espliciti, oppure inizio + finestra_ore."""
    from datetime import time as dt_time
    ini_raw = src.get("finestra_inizio") or base.get("finestra_inizio")
    fine_raw = src.get("finestra_fine") or base.get("finestra_fine")
    ore = _num(src.get("finestra_ore")) or _num(base.get("finestra_ore"))
    ini = _parse_time(ini_raw, 9)
    if fine_raw:
        fine = _parse_time(fine_raw, 18)
    elif ore:
        h = min(23.75, ini.hour + ini.minute / 60 + ore)
        fine = dt_time(int(h), int(round((h % 1) * 60)) % 60)
    else:
        fine = dt_time(18, 0)
    return ini, fine


def _profilo_motore(profile_raw) -> str:
    p = str(profile_raw or "Office").lower()
    profilo_map = {
        "last-mile": "Last-mile", "consegne": "Last-mile", "corriere": "Last-mile",
        "pool": "Pool Car", "condivise": "Pool Car",
        "furgoni": "Furgoni operativi", "operativi": "Furgoni operativi",
    }
    # Office/dipendenti/ufficio e anche "ibrido"/"phev" (alimentazione, non uso) → Office
    return next((v for k, v in profilo_map.items() if k in p), "Office")


def _consumo_bev_da_categoria(categoria: str) -> tuple[float, float]:
    """Consumo e batteria BEV per categoria; senza categoria i valori calibrati."""
    cat = (categoria or "").lower()
    consumo = {"citycar": 0.14, "berlina": 0.16, "compatta": 0.16, "suv compatto": 0.18, "suv grande": 0.23,
               "suv": 0.21, "station wagon": 0.18, "monovolume": 0.20, "furgone grande": 0.28,
               "furgone medio": 0.28, "furgone": 0.22, "pickup": 0.30}
    batteria = {"citycar": 40, "berlina": 50, "compatta": 50, "suv compatto": 60, "suv grande": 80, "suv": 70,
                "furgone grande": 75, "furgone medio": 75, "furgone": 50}
    c = next((v for k, v in consumo.items() if k in cat), BEV_STD["consumo_kwh_km"])
    b = next((v for k, v in batteria.items() if k in cat), BEV_STD["batteria_kwh"])
    return c, float(b)


def _mix(src: dict, base: dict) -> tuple[int, int, bool]:
    """(n_phev, n_bev, mix_dichiarato). Senza mix: alimentazione PHEV → tutti PHEV, altrimenti tutti BEV."""
    n_phev, n_bev = _num(src.get("n_phev")), _num(src.get("n_bev"))
    n_tot = _num(src.get("n_veicoli"))
    if n_phev is not None or n_bev is not None:
        n_phev, n_bev = int(n_phev or 0), int(n_bev or 0)
        if n_tot and n_phev + n_bev == 0:
            n_bev = int(n_tot)
        return n_phev, n_bev, True
    n = int(n_tot or 0)
    alim = str(src.get("alimentazione_attuale") or base.get("alimentazione_attuale") or "").lower()
    target = str(src.get("scenario") or base.get("scenario") or "").lower()
    if "phev" in alim or "plug" in alim or "phev" in target or "plug" in target:
        return n, 0, False
    return 0, n, False


def sedi_dal_profilo(profile: dict) -> list[dict]:
    """Lista delle sedi: dalla lista "sedi" se presente, altrimenti una sede dai campi generali."""
    from josa_core.modelli_auto import separa_auto_fuori_sede
    sedi = [s for s in (profile.get("sedi") or []) if isinstance(s, dict)]
    if not sedi:
        return separa_auto_fuori_sede([dict(profile, nome=profile.get("nome_sede") or "Sede")])
    out = []
    for i, s in enumerate(sedi):
        merged = {k: v for k, v in profile.items() if k != "sedi"}
        merged.update({k: v for k, v in s.items() if v is not None})
        merged["nome"] = s.get("nome") or f"Sede {i + 1}"
        merged["_unica_sede"] = len(sedi) == 1
        # n_veicoli/mix della sede non vanno ereditati dal totale di flotta
        for k in ("n_veicoli", "n_phev", "n_bev", "n_bev_esistenti", "n_phev_esistenti",
                  "punti_ac_esistenti", "punti_dc_esistenti", "n_posti_auto",
                  "lunghezza_dorsale_m", "costo_infrastruttura_eur", "tipo_scavo", "quadro_capiente",
                  "spesa_carburante_eur_anno", "conversioni_per_anno", "scadenze_nlt_mesi"):
            merged[k] = s.get(k)
        out.append(merged)
    # auto dell'elenco che non vengono in sede: gruppi a parte, senza punti di ricarica
    return separa_auto_fuori_sede(out)


IVA_CARBURANTE_PCT = 22.0   # aliquota ordinaria (DPR 633/1972, art. 16)


def _spesa_indicata(profile: dict) -> bool:
    if _num(profile.get("spesa_carburante_eur_anno")):
        return True
    return any(_num((s or {}).get("spesa_carburante_eur_anno")) for s in (profile.get("sedi") or []) if isinstance(s, dict))


def parametri_economici(profile: dict) -> tuple[dict, list[str]]:
    """Prezzi e ipotesi economiche: valore dell'utente o standard Y35, con la lista
    delle ipotesi usate (mai valori nascosti)."""
    ipotesi = []
    # prezzi dell'energia legati al PUN: valgono quelli del trimestre in corso
    for k in ("prezzo_energia_aziendale_eur_kwh", "prezzo_energia_domestica_eur_kwh"):
        STANDARD_Y35[k] = float(_ip.valore(k, STANDARD_Y35[k]))
    etichette = {
        "prezzo_energia_aziendale_eur_kwh": ("energia in azienda", "€/kWh"),
        "prezzo_energia_domestica_eur_kwh": ("energia a casa", "€/kWh"),
        "prezzo_energia_pubblica_eur_kwh": ("ricarica pubblica", "€/kWh"),
        "prezzo_carburante_eur_l": ("carburante dell'auto di oggi (gasolio, media MIMIT)", "€/l"),
        "prezzo_benzina_eur_l": ("benzina delle PHEV quando la batteria e' scarica (media MIMIT)", "€/l"),
        "consumo_carburante_l100km": ("consumo carburante attuale", "l/100 km"),
        "presenza_pct": ("veicoli presenti nel giorno di picco", "%"),
        "quota_ricarica_pubblica_pct": ("energia caricata alla colonnina pubblica", "%"),
        "costo_wallbox_casa_eur": ("wallbox domestica", "€ per conducente con ricarica a casa"),
        "quota_sede_con_wallbox_pct": ("energia caricata in sede da chi ha la wallbox", "% del fabbisogno"),
    }
    out = {}
    for k, (nome, um) in etichette.items():
        v = _num(profile.get(k))
        if v is None:
            v = STANDARD_Y35[k]
            cat = str(profile.get("categoria_veicolo") or "").lower()
            if k == "consumo_carburante_l100km" and (any(x in cat for x in ("furgon", "van", "pickup", "commerciale"))
                                                     or "last" in str(profile.get("profilo") or "").lower()):
                # furgoni: consumo dei veicoli commerciali leggeri (fonte nella tabella delle ipotesi)
                v = float(_ip.valore("furgone_diesel_l100km", 7.9))
                nome = "consumo carburante attuale dei furgoni diesel (dati UE sui furgoni)"
            ipotesi.append(f"{nome}: {v:g} {um} (ipotesi standard Y35" + (", senza IVA)" if k.startswith("prezzo") else ")"))
        out[k] = v
    out["giorni_lavorativi_anno"] = STANDARD_Y35["giorni_lavorativi_anno"]
    # Carburante del cliente: lo studio confronta tutto SENZA IVA (come i prezzi standard).
    # Prezzi e spesa dati dal cliente si considerano IVA inclusa (prezzo alla pompa, fuel card)
    # salvo indicazione contraria; l'IVA si toglie una volta sola e lo studio lo scrive.
    iva_ind = profile.get("carburante_iva_inclusa")
    scorpora = iva_ind is not False
    out["carburante_iva_scorporata"] = False
    out["carburante_iva_indicata"] = iva_ind in (True, False)
    f_iva = 1.0 + IVA_CARBURANTE_PCT / 100.0
    tolti = []
    for k, nome in (("prezzo_carburante_eur_l", "gasolio"), ("prezzo_benzina_eur_l", "benzina")):
        v = _num(profile.get(k))
        if v is None:
            continue
        out[k + "_cliente"] = v
        if scorpora:
            out[k] = round(v / f_iva, 4)
            tolti.append(f"{nome} {v:g} €/l -> {out[k]:.3f} €/l")
    if scorpora and _spesa_indicata(profile):
        out["carburante_iva_scorporata"] = True
        tolti.append("spesa carburante annua divisa per 1,22")
    # IVA non recuperabile su carburante ed energia di ricarica: e' un costo vero. Auto aziendali a uso
    # promiscuo: detraibile al 40% (art. 19-bis1, c. 1, lett. c, DPR 633/1972), quindi il 60% dell'IVA
    # si aggiunge al costo; veicoli strumentali: 100% detraibile, nessun costo in piu'.
    det = _num(profile.get("iva_detraibile_pct"))
    det = 40.0 if det is None else max(0.0, min(100.0, det))
    out["iva_detraibile_pct"] = det
    out["quota_partenze_brevi_pct"] = _num(profile.get("quota_partenze_brevi_pct"))
    out["costo_orario_personale_eur"] = _num(profile.get("costo_orario_personale_eur"))
    out["k_iva_non_detraibile"] = 1.0 + IVA_CARBURANTE_PCT / 100.0 * (1.0 - det / 100.0)
    ipotesi.append(f"IVA su carburante ed energia di ricarica detraibile al {det:g}%"
                   + (" (auto aziendali a uso promiscuo, art. 19-bis1 DPR 633/1972; 100% se i veicoli sono strumentali)"
                      if profile.get("iva_detraibile_pct") is None else " (indicato dal cliente)")
                   + (f": la quota non detraibile ({IVA_CARBURANTE_PCT * (1 - det / 100):.1f}% del prezzo senza IVA) "
                      "e' un costo e si conta nel risparmio" if det < 100 else ": nessuna IVA a costo"))
    if tolti:
        out["carburante_iva_scorporata"] = True
        ipotesi.append("IVA sul carburante del cliente: lo studio confronta tutti i costi senza IVA. "
                       + ("Il cliente ha indicato prezzi IVA inclusa" if iva_ind is True else
                          "Il cliente non ha detto se i prezzi del carburante comprendono l'IVA: li consideriamo IVA inclusa, "
                          "come alla pompa e sulla fuel card")
                       + f", quindi togliamo l'IVA al {IVA_CARBURANTE_PCT:g}%: " + "; ".join(tolti)
                       + ". Se erano gia' senza IVA il risparmio va ricalcolato senza questa correzione.")
    elif iva_ind is False and (_num(profile.get("prezzo_carburante_eur_l")) is not None or _spesa_indicata(profile)):
        ipotesi.append("IVA sul carburante del cliente: prezzi e spesa indicati gia' senza IVA, usati cosi' come sono.")
    # Flessibilita' energetica: prezzi per fascia oraria in sede. Una fascia non indicata
    # usa il prezzo in azienda; nessuna indicata = stesso costo in tutte le fasce.
    fasce = {f: _num(profile.get(f"prezzo_energia_{f.lower()}_eur_kwh")) for f in ("F1", "F2", "F3")}
    out["prezzi_fasce"] = fasce if any(v is not None for v in fasce.values()) else None
    if out["prezzi_fasce"] is None:
        ipotesi.append("energia in sede: stesso prezzo in tutte le fasce orarie F1/F2/F3 (prezzi per fascia non indicati)")
    uso = _uso.normalizza(profile.get("uso_auto"))
    out["uso_auto"] = uso or _uso.uso_standard()
    out["uso_auto_indicato"] = uso is not None
    if uso is None:
        ipotesi.append("uso delle auto non indicato: " + _uso.ETICHETTE[out["uso_auto"]]
                       + f". Ai km del casa-lavoro si aggiungono circa {_uso.km_extra_promiscuo():,.0f} km l'anno ".replace(",", ".")
                       + "di weekend e ferie per auto (dati europei, Oeko-Institut 2025), solo se il cliente non da' i km annui; "
                       "il lunedi' le auto senza wallbox ricaricano in sede anche i km del weekend")
    cv = _num(profile.get("km_dispersione_cv"))
    out["km_dispersione_cv"] = max(0.0, cv) if cv is not None else _uso.cv_km_standard()
    if cv is None and out["km_dispersione_cv"] > 0:
        ipotesi.append("km diversi tra le auto: dove non ci sono i km di ogni auto, le auto di un gruppo si dividono "
                       f"in fasce intorno alla media (scarto tipo {out['km_dispersione_cv'] * 100:.0f}% della media, "
                       "dati europei sulle plug-in, Plotz 2015), con lo stesso totale di km")
    q_phev = _num(profile.get("quota_elettrica_phev_pct"))
    out["quota_elettrica_phev_pct"] = q_phev if q_phev is not None else STANDARD_Y35["quota_elettrica_phev_pct"]
    out["quota_elettrica_phev_indicata"] = q_phev is not None
    out["tasso_sconto_pct"] = STANDARD_Y35["tasso_sconto_pct"]
    # Cambio auto sulla stessa colonnina: scelta operativa del cliente. Con la rotazione gestita
    # (notifica del CPMS a ricarica finita) 30 min, altrimenti 60 min (prudente).
    out["rotazione_gestita"] = profile.get("rotazione_gestita") is True
    out["tolleranza_tra_veicoli_min"] = STANDARD_Y35["tolleranza_rotazione_gestita_min" if out["rotazione_gestita"]
                                                     else "tolleranza_tra_veicoli_min"]
    # Wallbox domestiche nel CAPEX solo se le paga l'azienda (non indicato = incluse, prudente)
    out["wallbox_a_carico_azienda"] = profile.get("wallbox_a_carico_azienda") is not False
    out["wallbox_a_carico_indicato"] = profile.get("wallbox_a_carico_azienda") in (True, False)
    q_wb = _num(profile.get("quota_wallbox_non_usata_pct"))
    out["quota_wallbox_non_usata_pct"] = q_wb if q_wb is not None else STANDARD_Y35["quota_wallbox_non_usata_pct"]
    out["risparmio_manutenzione_eur_anno"] = _num(profile.get("risparmio_manutenzione_eur_anno")) or 0.0
    # Adeguamento rete nel payback principale (prudente, default) o solo come voce separata
    out["rete_nel_business_case"] = profile.get("adeguamento_rete_nel_payback") is not False
    if q_phev is None:
        ipotesi.append("PHEV: km in elettrico = quelli consentiti dalla batteria con una ricarica al giorno "
                       f"({PHEV_STD['autonomia_elettrica_km']:g} km standard Y35), il resto a carburante "
                       f"a {PHEV_STD['consumo_l100km']:g} l/100 km (consumo reale a batteria scarica, dati OBFCM)")
    ipotesi.append(f"tolleranza tra un veicolo e il successivo sulla stessa colonnina: {out['tolleranza_tra_veicoli_min']:g} min "
                   + ("(rotazione gestita con notifica del sistema di gestione)" if out["rotazione_gestita"]
                      else "(prudente, cambio auto senza notifiche; 30 min con rotazione gestita)"))
    ipotesi.append(f"tasso di sconto VAN: {out['tasso_sconto_pct']:g}%, rampa di adozione 30/90/100%")
    if not out["risparmio_manutenzione_eur_anno"]:
        ipotesi.append("risparmio di manutenzione non indicato: escluso dal business case")
    return out, ipotesi


def _catalogo_sede(catalogo: Optional[list]) -> list:
    """Catalogo della sede senza wallbox domestiche (non sono colonnine di sede)."""
    cat = [h for h in (catalogo or CATALOGO_SEDE_STD)
           if "casa" not in str(h.get("nome", "")).lower() and "domestic" not in str(h.get("nome", "")).lower()]
    return cat or list(CATALOGO_SEDE_STD)


def _tipi_da_esplorare(catalogo: list) -> list:
    """Come il percorso completo: il punto AC e la DC piu' piccola. Con piu' taglie DC
    l'ottimizzatore aggiunge DC anche dove bastano le AC (es. 9 AC + 2 DC invece di 10 AC)."""
    ac = [c["nome"] for c in catalogo if "DC" not in str(c["nome"]).upper()]
    dc = sorted((c for c in catalogo if "DC" in str(c["nome"]).upper()), key=lambda c: c["potenza_kw"])
    return ac + [dc[0]["nome"]] if dc else ac


def _notte_in_sede(sede: dict, profilo: str) -> tuple[bool, bool]:
    """(notte_in_sede, e' un'ipotesi). Se l'utente non lo dice: le auto dei dipendenti
    (Office) la sera vanno via, pool e mezzi operativi restano in sede."""
    v = sede.get("notte_in_sede")
    if isinstance(v, bool):
        return v, False
    if isinstance(v, str) and v.strip().lower() in ("si", "sì", "true", "yes", "no", "false"):
        return v.strip().lower() in ("si", "sì", "true", "yes"), False
    return profilo != "Office", True


def payload_sede(sede: dict, economia: dict, catalogo: Optional[list] = None) -> dict:
    """Payload del motore per una sede, con gli stessi parametri del percorso completo."""
    # Elenco flotta caricato dal cliente: consumi e autonomie dei modelli reali al posto delle medie
    from josa_core.modelli_auto import applica_flotta_sede
    sede, flotta_modelli = applica_flotta_sede(sede, giorni_anno=economia.get("giorni_lavorativi_anno"))
    n_phev, n_bev, mix_dichiarato = _mix(sede, sede)
    if n_phev + n_bev <= 0:
        raise ValueError(f"{sede.get('nome', 'Sede')}: numero di veicoli mancante")
    km_raw = _num(sede.get("km_giornalieri"))
    km_bev_g, km_phev_g = _num(sede.get("km_giornalieri_bev")), _num(sede.get("km_giornalieri_phev"))
    if (not km_raw or km_raw <= 0) and (km_bev_g or km_phev_g):
        # media pesata dei km per gruppo
        km_raw = ((km_bev_g or km_phev_g) * n_bev + (km_phev_g or km_bev_g) * n_phev) / max(1, n_bev + n_phev)
    # Uso dell'auto (casa-lavoro / promiscuo / commerciale): standard promiscuo. I km annui reali
    # del cliente sono il totale dell'anno; i km del giorno tipo dimensionano le colonnine.
    uso = _uso.normalizza(sede.get("uso_auto")) or economia.get("uso_auto") or _uso.uso_standard()
    km_anno_reale = _num(sede.get("km_anno"))
    km_giorno_indicato = bool(km_raw and km_raw > 0)
    if not km_raw or km_raw <= 0:
        if not km_anno_reale:
            raise ValueError(f"{sede.get('nome', 'Sede')}: km giornalieri mancanti")
        km_raw = _uso.km_giorno_da_anno(uso, km_anno_reale, economia["giorni_lavorativi_anno"])
    p_rete = _num(sede.get("p_rete_kw"))
    if not p_rete or p_rete <= 0:
        raise ValueError(f"{sede.get('nome', 'Sede')}: potenza disponibile (kW) mancante")
    ini, fine = _finestra(sede, sede)
    # finestra a cavallo della mezzanotte (es. 18:00-07:00): le auto restano in sede la notte
    a_cavallo = (fine.hour * 60 + fine.minute) <= (ini.hour * 60 + ini.minute)
    durata_min = max(15, (fine.hour * 60 + fine.minute) - (ini.hour * 60 + ini.minute) + (1440 if a_cavallo else 0))
    pct_casa = max(0.0, min(100.0, _num(sede.get("pct_casa")) or 0.0))
    casa = pct_casa > 0
    profilo = _profilo_motore(sede.get("profilo"))
    presenza = economia["presenza_pct"]
    notte_in_sede, notte_ipotesi = _notte_in_sede(sede, profilo)
    if a_cavallo and not notte_in_sede and sede.get("notte_in_sede") is None:
        # una finestra che passa la mezzanotte vuol dire che le auto dormono in sede
        notte_in_sede, notte_ipotesi = True, False

    comuni = dict(
        profilo=profilo, km_per_giro=km_raw, giri_per_veicolo_giorno=1,
        tempo_disponibile_min=durata_min, finestra_inizio=ini, finestra_fine=fine,
        quota_ricarica_deposito=1.0, k_factor=1.1, probabilita_utilizzo_pct=presenza,
        ricarica_domestica=casa, pct_veicoli_con_casa=pct_casa if casa else None,
        # False = la fine della finestra e' l'ora di partenza: la ricarica in sede finisce entro quell'ora
        ricarica_notturna_azienda=notte_in_sede,
    )
    gruppi = []
    cons_phev = _num(sede.get("consumo_kwh_km_phev")) or PHEV_STD["consumo_kwh_km"]
    aut_phev = _num(sede.get("autonomia_elettrica_km_phev")) or PHEV_STD["autonomia_elettrica_km"]
    phev_diesel = str(sede.get("alimentazione_phev") or "").strip().lower().startswith(("diesel", "gasolio"))
    l100_phev = _num(sede.get("consumo_carburante_phev_l100km")) or (
        float(_ip.valore("phev_consumo_diesel_l100km", 6.5)) if phev_diesel else PHEV_STD["consumo_l100km"])
    if n_phev:
        gruppi.append(dict(
            gruppo="PHEV", n_veicoli=n_phev, consumo_kwh_km=cons_phev,
            **({"km_per_giro": km_phev_g} if km_phev_g else {}),
            batteria_kwh=round(aut_phev * cons_phev / 0.7, 3), contemporanei_max=n_phev,
            potenza_max_ricarica_ac_kw=PHEV_STD["potenza_ac_kw"],
            autonomia_elettrica_km=round(aut_phev, 1),
            consumo_benzina_l100km=l100_phev, accetta_ricarica_dc=False,
            **{k: v for k, v in comuni.items() if not (km_phev_g and k == "km_per_giro")}))
    if n_bev:
        consumo, batteria = _consumo_bev_da_categoria(sede.get("categoria_veicolo") if not n_phev else "")
        consumo = _num(sede.get("consumo_kwh_km_bev")) or consumo
        batteria = _num(sede.get("batteria_kwh_bev")) or batteria
        gruppi.append(dict(
            gruppo="BEV", n_veicoli=n_bev, consumo_kwh_km=consumo, batteria_kwh=batteria,
            contemporanei_max=n_bev, potenza_max_ricarica_ac_kw=BEV_STD["potenza_ac_kw"],
            accetta_ricarica_dc=True, **dict(comuni, **({"km_per_giro": km_bev_g} if km_bev_g else {}))))

    fine_h = fine.hour + fine.minute / 60.0
    policy = {
        "p_rete_kw": p_rete, "p_shaving_kw": p_rete,
        "max_ac_veicoli_per_punto": 4, "max_dc_veicoli_per_punto": 6,
        # finestra a cavallo della mezzanotte: si attacca la presa fino a fine giornata, la ricarica
        # continua fino alla partenza del mattino
        "limite_ora_turno": 23.75 if a_cavallo else (fine_h if fine_h > 0 else 19.0),
        "hybrid_private_home_charging": casa,
        # chi ha la wallbox carica in sede solo questa quota del fabbisogno (0 = non si collega)
        "company_buffer_pct": economia["quota_sede_con_wallbox_pct"] if casa else 100,
        "sim_days": 1, "allow_oversizing": False,
    }
    # Flotta di oggi (base del risparmio e della CO2) e km dell'anno dalla spesa reale di carburante
    oggi = flotta_di_oggi(sede, economia, pct_casa)
    km_da_spesa = bool(_num(sede.get("spesa_carburante_eur_anno"))) and not km_anno_reale
    spesa_km = km_dalla_spesa(sede, economia, oggi, gruppi, n_phev - int(min(n_phev, _num(sede.get("n_phev_esistenti")) or 0)),
                              n_bev - int(min(n_bev, _num(sede.get("n_bev_esistenti")) or 0))) if km_da_spesa else None
    f_spesa = spesa_km["fattore_km"] if spesa_km else 1.0
    consumo_phev_adattato = adatta_consumo_phev(sede, oggi, spesa_km, gruppi)
    # Giorni diversi dal giorno tipo, nella stessa verifica settimanale (permanenza e bilanciamento):
    # il lunedi' le auto senza wallbox ricaricano in sede anche i km del weekend; nell'uso
    # commerciale ogni giorno una quota rientra da una trasferta.
    giorni = economia["giorni_lavorativi_anno"]
    # la spesa reale di carburante dell'anno comprende gia' tutti i km (weekend e trasferte):
    # senza km annui indicati, i km del giorno per i giorni lavorativi sono il totale
    speciali = {}
    fasce_km = {}
    for g in gruppi:
        km_g = g["km_per_giro"]
        reale = km_g * giorni * f_spesa if km_da_spesa else (None if (km_bev_g or km_phev_g) else km_anno_reale)
        # fasce di km solo per le auto aziendali (profilo Office): la fonte e' sulle auto; furgoni,
        # consegne e auto in pool restano con i km per giro indicati
        fasce = (_fasce_km_gruppo(g, uso, giorni, reale, km_da_spesa, flotta_modelli, economia, f_spesa) if profilo == "Office"
                 else [{"n": int(g["n_veicoli"]), "km_giorno": km_g, "gt": _uso.giorni_tipo(uso, km_g, giorni, reale),
                        "autonomia_km": g.get("autonomia_elettrica_km"), "fattore": 1.0, "origine": "uguali"}])
        fasce_km[g["gruppo"]] = fasce
        if len(fasce) > 1:
            # l'energia per auto della simulazione: ogni fascia con i suoi km (e autonomia PHEV)
            # elettriche: in sede al massimo i km senza sosta, il resto e' ricarica per strada
            g["classi_km"] = [[fa["n"], round(fa["km_giorno"] if g["gruppo"] == "PHEV" else _uso.km_in_sede_bev(fa["km_giorno"]), 2)] + (
                [round(fa["autonomia_km"], 2)] if g["gruppo"] == "PHEV" and fa.get("autonomia_km") else [])
                for fa in fasce]
            km_media = sum(fa["n"] * fa["km_giorno"] for fa in fasce) / max(1, g["n_veicoli"])
            if fasce[0]["origine"] == "elenco" and abs(km_media - km_g) > 0.05:
                g["km_per_giro"] = round(km_media, 2)    # giorno tipo dai km annui delle singole auto
        for i, fa in enumerate(fasce):
            sp = _uso.giorni_speciali(uso, fa["gt"])
            if sp and g["gruppo"] == "BEV":
                sp = _uso.speciali_bev(sp)
            elif sp and g["gruppo"] == "PHEV":
                sp = _uso.speciali_phev(sp, fa.get("autonomia_km") or g.get("autonomia_elettrica_km"))
            if sp:
                speciali[f"{g['gruppo']}|{i + 1}" if len(fasce) > 1 else g["gruppo"]] = sp
    if speciali:
        policy["giorni_speciali"] = speciali
    if any(fa["origine"] == "elenco" for ff in fasce_km.values() for fa in ff):
        # km dalle singole auto: i km del giorno tipo per gruppo vengono dalle fasce
        for g in gruppi:
            if g["gruppo"] == "BEV":
                km_bev_g = g["km_per_giro"]
            elif g["gruppo"] == "PHEV":
                km_phev_g = g["km_per_giro"]
        km_raw = sum(g["km_per_giro"] * g["n_veicoli"] for g in gruppi) / max(1, n_phev + n_bev)
    budget = _num(sede.get("budget_eur"))
    catalogo_sede = _catalogo_sede(catalogo)
    n_tot = n_phev + n_bev
    adeg = _num(sede.get("adeguamento_rete_eur"))
    adeg_ipotesi = adeg is None
    if adeg is None:
        adeg = (STANDARD_Y35["adeguamento_rete_sede_minore_eur"] if n_tot < STANDARD_Y35["soglia_sede_minore_veicoli"]
                else STANDARD_Y35["adeguamento_rete_eur"])
    km_anno_veicolo = km_anno_reale or km_raw * economia["giorni_lavorativi_anno"] * f_spesa
    n_bev_es = int(min(n_bev, _num(sede.get("n_bev_esistenti")) or 0))
    n_phev_es = int(min(n_phev, _num(sede.get("n_phev_esistenti")) or 0))
    return {
        "nome": sede.get("nome") or "Sede",
        # auto che non vengono in sede (elenco flotta, colonna "In sede" = 0): nessun punto di ricarica
        "fuori_sede": sede.get("fuori_sede"), "sede_di": sede.get("sede_di"),
        "auto_fuori_sede": int(sede.get("auto_fuori_sede") or 0),
        "gruppi": gruppi,
        "catalogo_hardware": catalogo_sede,
        "policy": policy,
        "budget_max_eur": budget if budget and budget > 0 else BUDGET_SENZA_VINCOLO_EUR,
        "budget_indicato": bool(budget and budget > 0),
        "tipi_hardware_da_esplorare": _tipi_da_esplorare(catalogo_sede),
        "beam_size": 5, "patience": 12, "max_steps": 120,
        "n_phev": n_phev, "n_bev": n_bev, "mix_dichiarato": mix_dichiarato,
        "pct_casa": pct_casa, "km_giornalieri": km_raw, "km_anno_veicolo": km_anno_veicolo,
        "uso_auto": uso, "km_anno_reale": km_anno_reale, "km_giorno_indicato": km_giorno_indicato,
        "km_totali_da_spesa": km_da_spesa, "spesa_km": spesa_km, "fattore_km_spesa": f_spesa,
        "consumo_phev_adattato": consumo_phev_adattato,
        "oggi": oggi,
        "km_giornalieri_bev": km_bev_g or km_raw, "km_giornalieri_phev": km_phev_g or km_raw,
        "km_per_gruppo": bool(km_bev_g or km_phev_g),
        "n_bev_esistenti": n_bev_es, "n_phev_esistenti": n_phev_es,
        "punti_ac_esistenti": int(_num(sede.get("punti_ac_esistenti")) or 0),
        "punti_dc_esistenti": int(_num(sede.get("punti_dc_esistenti")) or 0),
        "spesa_carburante_eur_anno": _num(sede.get("spesa_carburante_eur_anno")),
        "alimentazione_phev": "diesel" if phev_diesel else "benzina",
        "conversioni_per_anno": _lista_num(sede.get("conversioni_per_anno")),
        "scadenze_nlt_mesi": _lista_num(sede.get("scadenze_nlt_mesi")),
        "adeguamento_rete_eur": adeg, "adeguamento_rete_ipotesi": adeg_ipotesi,
        "notte_in_sede": notte_in_sede, "notte_in_sede_ipotesi": notte_ipotesi,
        "finestra": f"{ini.strftime('%H:%M')}-{fine.strftime('%H:%M')}",
        # Normativa DM 28/10/2025: posti auto del parcheggio (None = da chiedere, non si inventa)
        "n_posti_auto": int(_num(sede.get("n_posti_auto"))) if _num(sede.get("n_posti_auto")) else None,
        "tipo_intervento": _tipo_intervento(sede.get("tipo_edificio")),
        "accesso_pubblico": _vero(sede.get("accesso_pubblico")) if sede.get("accesso_pubblico") is not None else False,
        # Infrastruttura elettrica (dorsale, quadri, scavi): distanza o costo da preventivo, se noti
        "lunghezza_dorsale_m": _num(sede.get("lunghezza_dorsale_m")),
        "tipo_scavo": sede.get("tipo_scavo") or None,
        "quadro_capiente": _sino(sede.get("quadro_capiente")),
        "costo_infrastruttura_eur": _num(sede.get("costo_infrastruttura_eur")),
        # Modelli reali dall'elenco flotta (None = medie standard)
        "flotta_modelli": flotta_modelli,
        # km diversi tra le auto: fasce per gruppo (elenco del cliente o distribuzione standard)
        "fasce_km": fasce_km,
    }


def flotta_di_oggi(sede: dict, economia: dict, pct_casa: float) -> dict:
    """Veicoli di oggi da sostituire: la base del risparmio e della CO2.

    gasolio (standard), benzina, oppure ibride plug-in gia' in uso che oggi caricano poco
    ("quota_elettrica_oggi_pct", standard: auto aziendali ICCT 2022). Consumo del cliente se
    indicato, altrimenti dalla tabella delle ipotesi (OBFCM). L'energia che le plug-in di oggi
    caricano costa il prezzo di casa: le plug-in aziendali che caricano poco lo fanno quasi sempre a
    casa, anche con una presa normale (oggi in sede non ci sono colonnine per loro)."""
    a = str(sede.get("alimentazione_attuale") or "").strip().lower()
    tipo = ("phev" if any(x in a for x in ("phev", "plug")) else
            "benzina" if any(x in a for x in ("benzin", "ibrid", "hybrid", "gpl", "metano")) else "diesel")
    l100_cli = _num(sede.get("consumo_carburante_l100km"))
    # furgoni (categoria del veicolo o profilo consegne): consumo diesel dei veicoli commerciali, non dell'auto
    cat = str(sede.get("categoria_veicolo") or "").lower()
    furgone = any(x in cat for x in ("furgon", "van", "pickup", "commerciale")) or "last" in str(sede.get("profilo") or "").lower()
    l100_std = {"diesel": float(_ip.valore("furgone_diesel_l100km", 7.9) if furgone else _ip.valore("auto_diesel_l100km", 6.9)),
                "benzina": float(_ip.valore("auto_benzina_l100km", 7.9)),
                "phev": float(_ip.valore("phev_consumo_benzina_l100km", 7.4))}[tipo]
    # un solo prezzo del carburante dal cliente e auto di oggi a benzina o plug-in: e' il prezzo di
    # quello che compra oggi, quindi vale per la benzina (anche per la benzina delle PHEV del piano)
    prezzo_unico = (tipo != "diesel" and economia.get("prezzo_carburante_eur_l_cliente") is not None
                    and economia.get("prezzo_benzina_eur_l_cliente") is None)
    prezzo = economia["prezzo_carburante_eur_l"] if (tipo == "diesel" or prezzo_unico) else \
        float(economia.get("prezzo_benzina_eur_l") or economia["prezzo_carburante_eur_l"])
    q = 0.0
    q_ind = None
    if tipo == "phev":
        q_ind = _num(sede.get("quota_elettrica_oggi_pct"))
        q = (q_ind if q_ind is not None else float(_ip.valore("phev_quota_elettrica_aziendale_reale_pct", 15))) / 100.0
    # le plug-in aziendali di oggi caricano poco e quasi sempre a casa (anche con una presa normale)
    p_el = economia["prezzo_energia_domestica_eur_kwh"]
    return {"prezzo_benzina_eur_l": float(prezzo) if prezzo_unico else None, "tipo": tipo, "indicato": bool(a), "furgone": furgone, "l100km": l100_cli or l100_std, "l100km_std": l100_std,
            "l100km_cliente": l100_cli is not None, "prezzo_eur_l": float(prezzo),
            "combustibile": "diesel" if tipo == "diesel" else "benzina",
            "quota_elettrica": q, "quota_elettrica_indicata": q_ind is not None,
            "consumo_kwh_km": _num(sede.get("consumo_kwh_km_phev")) or PHEV_STD["consumo_kwh_km"],
            "prezzo_energia_eur_kwh": round(p_el, 4)}


# Spesa di carburante coerente con i km: consumo implicito entro questa fascia attorno allo
# standard (o al consumo del cliente) = i km del cliente sono giusti; sopra = la spesa comprende
# altri km (weekend, trasferte), che si ricavano dai litri al consumo standard.
FASCIA_CONSUMO_IMPLICITO = (0.7, 1.3)


def km_dalla_spesa(sede: dict, economia: dict, oggi: dict, gruppi: list, n_phev_conv: int, n_bev_conv: int) -> Optional[dict]:
    """Km dell'anno quando il cliente da' la spesa di carburante ma non i km annui.

    La spesa comprende tutti i km dell'anno: litri = spesa / prezzo. Se con i km del giorno tipo
    x giorni lavorativi il consumo che ne esce e' plausibile, i km restano quelli e la CO2 usa i
    litri veri; se e' troppo alto la spesa comprende altri km e i km dell'anno si ricavano dai
    litri al consumo standard (fattore_km > 1); se e' troppo basso si segnala."""
    spesa = _num(sede.get("spesa_carburante_eur_anno"))
    if not spesa:
        return None
    if economia.get("carburante_iva_scorporata"):
        spesa = spesa / (1.0 + IVA_CARBURANTE_PCT / 100.0)
    giorni = economia["giorni_lavorativi_anno"]
    n = {"PHEV": n_phev_conv, "BEV": n_bev_conv}
    km_base = sum(n.get(g["gruppo"], 0) * g["km_per_giro"] * giorni for g in gruppi)
    if km_base <= 0:
        return None
    litri = spesa / oggi["prezzo_eur_l"]
    km_carb = km_base * (1.0 - oggi["quota_elettrica"])
    l100_impl = litri * 100.0 / km_carb if km_carb > 0 else 0.0
    rif = oggi["l100km"]
    lo, hi = FASCIA_CONSUMO_IMPLICITO
    f, esito = 1.0, "coerente"
    if l100_impl > hi * rif:
        f, esito = l100_impl / rif, "piu_km"
    elif l100_impl < lo * rif:
        esito = "spesa_bassa"
    return {"spesa_senza_iva_eur": round(spesa, 2), "litri_anno": round(litri), "km_giorno_tipo_anno": round(km_base),
            "km_anno": round(km_base * f), "l100km_implicito": round(l100_impl, 2), "l100km_riferimento": rif,
            "fattore_km": round(f, 4), "esito": esito}


def adatta_consumo_phev(sede: dict, oggi: dict, spesa_km: Optional[dict], gruppi: list) -> Optional[dict]:
    """Consumo a carburante delle PHEV del piano coerente con quello reale delle auto di oggi.

    Lo standard delle PHEV a batteria scarica (OBFCM) e' una media europea, come lo standard
    delle auto di oggi. Quando il cliente da' il suo consumo reale (spesa di carburante coerente
    con i km, o l/100 km indicati), le sue auto consumano diverso dalla media (strade, stile di
    guida, modelli): le PHEV che le sostituiscono fanno gli stessi percorsi, quindi il loro consumo
    standard si scala con lo stesso rapporto. Senza questo, auto di oggi al consumo reale contro
    PHEV alla media europea: il confronto non e' alla pari. Rapporto entro FASCIA_CONSUMO_IMPLICITO.
    Non si tocca un consumo PHEV indicato dal cliente."""
    phev = next((g for g in gruppi if g["gruppo"] == "PHEV"), None)
    if not phev or (_num(sede.get("consumo_carburante_phev_l100km")) and not sede.get("_consumo_phev_da_elenco")):
        return None     # consumo PHEV indicato dal cliente: resta com'e' (quello dell'elenco auto e' lo standard)
    rif_std = float(oggi.get("l100km_std") or oggi["l100km"])
    if spesa_km and spesa_km["esito"] != "piu_km":
        reale, origine = float(spesa_km["l100km_implicito"]), "spesa"
    elif oggi.get("l100km_cliente"):
        reale, origine = float(oggi["l100km"]), "cliente"
    else:
        return None
    lo, hi = FASCIA_CONSUMO_IMPLICITO
    r = max(lo, min(hi, reale / rif_std)) if rif_std > 0 else 1.0
    if abs(r - 1.0) < 0.01:
        return None
    std = float(phev["consumo_benzina_l100km"])
    phev["consumo_benzina_l100km"] = round(std * r, 2)
    return {"l100km_standard": std, "l100km_adattato": phev["consumo_benzina_l100km"], "rapporto": round(r, 4),
            "l100km_oggi_reale": round(reale, 2), "l100km_oggi_standard": rif_std, "origine": origine}


def _fasce_km_gruppo(g: dict, uso: str, giorni: int, reale: Optional[float], km_da_spesa: bool,
                     flotta_modelli: Optional[dict], economia: dict, f_spesa: float = 1.0) -> list:
    """Fasce di auto del gruppo con i loro km: [{n, km_giorno, gt, autonomia_km, fattore, origine}].

    Con l'elenco auto del cliente (km di ogni auto) le fasce sono le sue auto ordinate per km;
    altrimenti una distribuzione standard intorno alla media (stesso totale, fonte in
    ipotesi_y35.json). gt = i giorni dell'anno di un'auto della fascia (josa_core.uso_auto):
    le fasce variano le auto, l'uso dell'auto varia i giorni, una sola volta ciascuno."""
    tipo, n = g["gruppo"], int(g["n_veicoli"])
    km_g = float(g["km_per_giro"])
    aut = g.get("autonomia_elettrica_km")
    righe = [r for r in ((flotta_modelli or {}).get("righe") or [])
             if r.get("alimentazione") == tipo and r.get("km_indicato")]
    if righe and sum(int(r.get("n") or 1) for r in righe) == n and n > 1:
        auto = [{"n": int(r.get("n") or 1), "km_anno": r.get("km_anno") if r.get("km_anno") else None,
                 "km_giorno": None if r.get("km_anno") else r.get("km_giorno"),
                 "autonomia": r.get("autonomia_scenario_km") if tipo == "PHEV" else None} for r in righe]
        out = []
        for fa in _uso.fasce_da_elenco(auto):
            if fa["km_anno"]:
                ka = fa["km_anno"]
                # il km annuo della singola auto e' il totale reale: il giorno tipo si ricava dall'uso
                kg = _uso.km_giorno_da_anno(uso, ka, giorni)
                re_ = ka
            else:
                kg = float(fa["km_giorno"] or km_g)
                re_ = kg * giorni * f_spesa if km_da_spesa else None
            a_f = fa["autonomia"] if fa.get("autonomia") else aut
            out.append({"n": fa["n"], "km_giorno": kg, "gt": _uso.giorni_tipo(uso, kg, giorni, re_),
                        "autonomia_km": a_f, "fattore": None, "origine": "elenco"})
        if sum(fa["n"] for fa in out) == n:
            return out
    gt = _uso.giorni_tipo(uso, km_g, giorni, reale)
    return [{"n": c, "km_giorno": km_g * f, "gt": _uso.scala(gt, f), "autonomia_km": aut,
             "fattore": f, "origine": "standard" if c < n else "uguali"}
            for c, f in _uso.fasce_standard(n, economia.get("km_dispersione_cv"))]


def _tipo_intervento(tipo_edificio) -> str:
    """Tipo di intervento per il DM 28/10/2025 dal tipo di edificio indicato in chat (default: esistente)."""
    t = str(tipo_edificio or "").lower()
    if "nuov" in t or "costruz" in t:
        return "nuova_costruzione"
    if "ristruttur" in t:
        return "ristrutturazione_importante"
    return "esistente"


def _sino(v) -> Optional[bool]:
    """True / False da si/no (anche testo); None se non lo sa."""
    if isinstance(v, bool) or v is None:
        return v
    t = str(v).strip().lower()
    return True if t in ("si", "sì", "yes", "true", "1") else False if t in ("no", "false", "0") else None


def profile_to_analysis_payload(profile: dict, catalogo_default: Optional[list] = None) -> dict:
    """
    Converte il profilo conversazionale negli input strutturati del motore.
    Non modifica nessuna logica del motore — solo traduzione dei campi.
    Ritorna il payload della prima sede piu' la lista completa in "sedi".
    """
    economia, ipotesi = parametri_economici(profile)
    sedi = [payload_sede(s, economia, catalogo_default) for s in sedi_dal_profilo(profile)]
    primo = dict(sedi[0])
    primo.update({"sedi": sedi, "economia": economia, "ipotesi": ipotesi, "profilo_conversazionale": profile})
    return primo
