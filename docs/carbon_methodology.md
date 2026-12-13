# Carbon Accounting: descrizione della metodologia

**Metodologia allineata alla ISO 14064-2, verificabile da terza parte.**
Versione metodologia 1.2.0 · libreria fattori `2026.12-2` · modulo `josa_core/carbon/`. Le modifiche sono nel registro in fondo (§13).

Questo documento descrive come il tool Y35 quantifica la riduzione delle emissioni GHG ottenuta elettrificando una flotta aziendale. È strutturato come la descrizione di progetto richiesta dalla ISO 14064-2 e va consegnato al verificatore insieme al pacchetto evidenze (`POST /api/v1/carbon/evidence-pack`).

## 1. Descrizione del progetto

Il progetto sostituisce veicoli a combustione (gasolio o benzina) con veicoli elettrici (BEV) o ibridi plug-in (PHEV), ricaricati in deposito, a casa dei dipendenti o su colonnine pubbliche. Il servizio fornito resta lo stesso: gli stessi km percorsi dagli stessi gruppi flotta.

- **Proponente**: l'azienda che gestisce la flotta, titolare delle riduzioni. EV Field Service Srl (Y35) ha il ruolo di **consulente**: predispone il calcolo e i documenti, non è titolare delle riduzioni (vedi §12).
- **Unità funzionale**: km percorsi dalla flotta nel periodo.
- **Gas considerati**: CO2. CH4 e N2O della combustione sono esclusi in modo conservativo (vedi §3); il modulo supporta fattori in CO2e e GWP AR5/AR6 per estensioni future.

## 2. Scenario di baseline

Lo scenario di baseline è la flotta a combustione che percorre gli stessi km. Dalla versione 1.1.0 il modulo identifica la baseline scegliendo tra due alternative plausibili in assenza del progetto:

| Alternativa | Consumo usato | Quando è disponibile |
|---|---|---|
| `veicolo_attuale` | consumo del veicolo in uso: storico misurato da fuel card (ex-post, §2.1) oppure parametro `baseline_km_l` / `fuel.diesel_km_l` | sempre |
| `sostituto_combustione` | `baseline_sostituto_km_l`: consumo WLTP del modello a combustione che avrebbe sostituito il veicolo al rinnovo del noleggio | se indicato nel gruppo |

`carbon.baseline_metodo`:
- `piu_conservativa` (default): per ogni gruppo il consumo più efficiente tra le due alternative (meno litri, baseline più bassa, riduzione più prudente);
- `veicolo_attuale`: il veicolo in uso;
- `sostituto_combustione`: il sostituto, se indicato.

Con `data_fine_contratto` del veicolo attuale, la parte del periodo successiva alla fine del contratto usa **sempre** il sostituto, se indicato (pro-rata sui giorni; nell'ex-ante il periodo è l'anno `anno_inizio`).

Il risultato contiene `baseline_alternative`: le alternative considerate, le emissioni di ciascuna (totale e per gruppo), quella scelta e la motivazione. La stessa sezione è nel pacchetto evidenze. Se un gruppo non ha `baseline_sostituto_km_l`, il risultato riporta l'avvertenza: "baseline basata sul solo veicolo attuale: il verificatore può chiedere il confronto con un sostituto a combustione".

`BE = Σ_gruppi km × (1 / consumo_baseline km/L) × FE_combustibile × (1 − quota_biogenica)`

- `consumo_baseline`: quello dell'alternativa scelta (sopra).
- `combustibile`: `carbon.baseline_combustibile`, oppure `baseline_combustibile` del gruppo.
- `quota_biogenica`: `carbon.quota_biocarburante_pct`; se non indicata, la voce di libreria `quota_bio_gasolio_it_<anno>` (vedi §7).

### 2.1 Baseline ex-post da dati storici misurati

`POST /api/v1/carbon/baseline/import` legge l'export fuel card dei 12 mesi prima del progetto (CSV con targa o gruppo, data, litri, km percorsi oppure odometro; `assegnazione_targhe` collega le targhe ai gruppi; con `data_inizio_progetto` si usano solo i 12 mesi precedenti). Con l'odometro il calcolo è pieno-pieno per targa: km = ultima lettura − prima lettura, litri = rifornimenti esclusi il primo.

Per gruppo restituisce km/L misurati, numero di rifornimenti, veicoli, periodo coperto. Controlli QA/QC: litri negativi (riga scartata), km/L fuori 5–30 (per targa: avviso; per gruppo: la baseline non è utilizzabile), buchi > 45 giorni tra rifornimenti, targhe non assegnate a gruppi, odometro in diminuzione, copertura inferiore a 12 mesi.

Il campo `per_gruppo` si passa come `baseline_storica` a `/api/v1/carbon/ex-post`: per quei gruppi i km/L storici sostituiscono `diesel_km_l`. Il breakdown segna la fonte del consumo (`fonte_km_l`: `storico_fuel_card` | `parametro` | `sostituto_wltp`). Se un gruppo usa ancora il parametro, il risultato riporta un'avvertenza ed è marcato `qualita_dati: "non idoneo alla verifica"`.
- **Km nell'ex-ante**: stesse regole del generatore eventi della simulazione. I km per gruppo sono `n_veicoli × km_per_giro × giri_per_veicolo_giorno × probabilità_utilizzo`, con un solo giro al giorno per i gruppi pendolari.

## 3. Confine di progetto (SSR)

| Sorgente / assorbitore / serbatoio | Scenario | Inclusa | Motivazione |
|---|---|---|---|
| Combustione carburante nei veicoli | baseline | sì (CO2) | Sorgente principale controllata. CH4/N2O < 1% allo scarico: escluderli riduce la baseline (conservativo). |
| Benzina dei PHEV oltre l'autonomia elettrica | progetto | sì | Sorgente controllata. |
| Elettricità di rete per la ricarica (deposito, casa, pubblica) | progetto | sì | Sorgente correlata. Con `elettricita_gas = co2` la riga riporta la motivazione quantitativa dell'esclusione di CH4/N2O (§4). |
| Perdite di trasmissione e distribuzione | progetto | sì | Già comprese nel fattore ISPRA dei consumi elettrici. |
| Fotovoltaico in sito autoconsumato | progetto | sì | Emissioni operative nulle, solo per la quota dichiarata. |
| Well-to-tank di carburanti ed elettricità | entrambi | no (opzionale) | L'esclusione abbassa la baseline più del progetto: conservativa. Se si include, serve anche il fattore upstream dell'elettricità. |
| Produzione di veicoli e batterie | entrambi | no | Ciclo di vita, fuori dal perimetro operativo. |
| Costruzione dell'infrastruttura di ricarica | progetto | no | Una tantum, non significativa. |
| Refrigeranti A/C | entrambi | no | Equivalenti nei due scenari. |

La tabella è generata dal codice (`methodology.project_boundary`) e inclusa in ogni risultato.

## 4. Quantificazione delle emissioni di progetto

`PE = kWh_deposito_rete × FE_dep + kWh_casa × FE_rete + kWh_pubblica × FE_rete + litri_PHEV × FE_benzina`

| Fonte | Ex-ante (simulazione) | Ex-post (monitoraggio) |
|---|---|---|
| Deposito | `kpi.e_int` | contatore / export sessioni CPMS |
| Casa | `kpi.e_home_private` | wallbox o rimborsi |
| Pubblica | `kpi.e_ext` + `kpi.e_unserved` (l'energia non servita viene attribuita alla pubblica, scelta conservativa) | fatture o app dei CPO |
| Benzina PHEV | km oltre `autonomia_elettrica_km` × `consumo_benzina_l100km` | fuel card |

**Fattore di rete.**
- **Location-based (default)**: fattore ISPRA dei consumi elettrici, il più recente con stato *definitivo*. Include perdite di rete e import, quindi il modulo non aggiunge perdite.
- **Gas del fattore elettrico** (`carbon.elettricita_gas`): `co2e` (CO2+CH4+N2O) è il default quando in libreria è compilata la voce `elettricita_it_consumi_<anno>_co2e`; altrimenti `co2`. ISPRA (Rapporti 413/2025) pubblica per i consumi elettrici solo il fattore di CO2 (Tab. 1.3); i fattori in CO2eq della Tab. 1.5 riguardano la sola produzione termoelettrica. La voce CO2e resta quindi `da_compilare` e il calcolo usa `co2`, con questa motivazione quantitativa nel confine SSR: nel 2023 CH4 e N2O valgono (0,65 + 1,08) / 253,00 = **0,68%** delle emissioni GHG termoelettriche (ISPRA Tab. 1.5; il testo indica 0,4–0,7% per il settore elettrico), cioè circa 1,6 g CO2e/kWh sul fattore di 234,7 g/kWh. È sotto la soglia di materialità dell'1% ed è compreso nell'incertezza del fattore elettrico (§5.1). Chiedere `co2e` con la voce non compilata è un errore 422; si può fornire il valore con `fattori_override` indicandone la fonte.
- **Market-based**: la quota di deposito coperta da GO/PPA documentate vale zero. Il resto del deposito, la ricarica domestica e la pubblica usano il residual mix AIB, che va fornito dall'utente.
- **Profilo orario (opzionale, location-based)**: 24 fattori orari pesati sulla curva di ricarica del deposito.
- **FV in sito**: la quota dichiarata del prelievo di deposito vale zero, fino al massimo del prelievo stesso.

L'energia simulata deriva dal consumo dei veicoli (`consumo_kwh_km`). Se il dato è un consumo WLTP, è già misurato alla presa e comprende le perdite di ricarica.

## 5. Riduzione

`ER_lorda = BE − PE − LE`; `ER_netta = ER_lorda × (1 − sconto_incertezza)`

- `LE` (leakage): default 0. La flotta sostituita esce dal parco dell'azienda e il modulo non attribuisce riduzioni per i veicoli rivenduti. È valorizzabile in `leakage_tco2e_anno`.
- `sconto_incertezza`: con `incertezza_metodo = calcolata` (default) è l'incertezza della riduzione al 95% calcolata come in §5.1; con `manuale` è `incertezza_pct` (0–50%).
- **Ex-ante**: giorno tipo × `giorni_operativi_anno` (default 365, come i calcoli economici del tool). È sempre etichettata come stima non verificata.
- **Ex-post**: totali per periodo misurato, più un totale complessivo calcolato con gli stessi fattori. Solo l'ex-post è adatto alla verifica da terza parte.

### 5.1 Valutazione quantitativa dell'incertezza (`uncertainty.py`)

Metodo IPCC 2006, Vol. 1, cap. 3, Approach 1: le incertezze relative (semi-ampiezza dell'intervallo al 95%) dei fattori moltiplicativi di un termine si combinano in quadratura; le incertezze assolute dei termini sommati si combinano in quadratura.

- **U(BE)**: km per gruppo (solo ex-post), consumo km/L per gruppo (`parametro` 15%, `storico_fuel_card` 4%, `sostituto_wltp` 15%), fattore del carburante.
- **U(PE)**: kWh per fonte (deposito, casa, pubblica), fattore elettrico, litri benzina PHEV e fattore benzina.
- **Componente comune** (solo ex-ante): i km dichiarati determinano sia i litri della baseline sia i kWh del progetto, quindi agiscono direttamente sulla riduzione.
- `U(ER) = √(U(BE)² + U(PE)² + U(comune)²)`; sconto = `U(ER) / ER_lorda`. Trattare BE e PE come indipendenti sovrastima l'incertezza della differenza: scelta conservativa.

Le incertezze per fonte dati e per fattore sono configurabili in `factors_it.json`, sezione `incertezze`, ciascuna con fonte o motivazione: contatore MID 1% (classe B, EN 50470-3), export CPMS 2%, wallbox con misura 2%, rimborsi casa stimati 20%, fatture CPO 2%, ricevute caricate dal conducente 5%, telematica 2%, odometro 4%, foto del contachilometri 5%, fuel card 0,5% (MID, classe 0,5), km dichiarati 10% e simulazione 10% (ex-ante), fattore gasolio 2% e benzina 5% (intervalli IPCC 2006 Vol. 2 Tab. 3.2.1), fattore elettrico 5%. Le voci con stato `ipotesi_motivata` sono default prudenziali che il verificatore può chiedere di modificare.

Nell'ex-post la fonte di ogni grandezza si indica per periodo (`fonte_km`, `fonte_kwh_deposito`, `fonte_kwh_domestica`, `fonte_kwh_pubblica`, `fonte_litri_phev`) oppure viene riconosciuta dal testo `fonte_dati` (es. "contatore MID", "CPMS", "telematica"); in assenza si usa il default prudente (odometro, export CPMS, rimborsi stimati, fatture CPO). Nel totale si usa, per ogni grandezza, la fonte più incerta tra i periodi.

Il risultato riporta in `incertezza` il dettaglio per fonte, le incertezze di BE, PE e riduzione, l'intervallo al 95% e lo sconto applicato.

## 6. Fattori di emissione (libreria `factors_it.json`)

| ID | Valore | Fonte |
|---|---|---|
| `elettricita_it_consumi_2023` | 0,2347 kgCO2/kWh (definitivo, default) | ISPRA Rapporti 413/2025, Tab. 1.3, "Consumi elettrici" |
| `elettricita_it_consumi_2024p` | 0,1989 kgCO2/kWh (preliminare) | ISPRA Rapporti 413/2025, Tab. 1.3 |
| `gasolio_combustione` | 2,630 kgCO2/L | MASE, Tabella parametri standard nazionali 2022-2024 (fonte ISPRA, validi per il 2025), "Gasolio per autotrazione" 3,150 tCO2/t × 0,835 kg/L |
| `benzina_combustione` | 2,348 kgCO2/L | MASE, Tabella parametri standard nazionali 2022-2024, "Benzina senza piombo per autotrazione" 3,152 tCO2/t × 0,745 kg/L |
| `gasolio_wtt` | 0,626 kgCO2e/L | DESNZ 2025, methodology paper, Tab. 5 (17,5 kgCO2e/GJ) |
| `benzina_wtt` | 0,588 kgCO2e/L | DESNZ 2025, methodology paper, Tab. 5 (18,3 kgCO2e/GJ) |
| `elettricita_it_consumi_2023_co2e` | **da compilare** (null) | ISPRA non pubblica il fattore dei consumi in CO2eq: inserirlo quando disponibile (§4) |
| `quota_ch4_n2o_termoelettrico_2023` | 0,68% (riferimento) | ISPRA Rapporti 413/2025, Tab. 1.5: motiva l'esclusione di CH4/N2O, non è un fattore |
| `quota_bio_gasolio_it_2024` | **da compilare** (null) | Dato ufficiale nazionale della quota di biocarburante nel gasolio (§7) |

**Aggiornamento.** Quando ISPRA pubblica una nuova edizione (es. Rapporti 430/2026 con il dato 2024 definitivo), si aggiunge la voce al file e si incrementa `versione`. Per un singolo calcolo si può usare `fattori_override`: il valore sostituito resta tracciato con stato `override_utente`, il valore originale e la fonte dichiarata. Un override non cambia quale fattore viene selezionato di default.

**Aggiornamento annuale.** La tabella MASE dei parametri standard viene ripubblicata ogni anno con la media degli ultimi tre anni di inventario. A ogni nuova edizione vanno aggiornate le due righe "per autotrazione" e la versione della libreria. Le densità (0,835 e 0,745 kg/L) sono valori tipici di norma: se il fornitore di carburante dichiara le proprie, quelle sono più precise.

## 7. Conservatività e punti aperti

- Esclusi CH4/N2O nella baseline e WTT di default: entrambe le scelte riducono la riduzione dichiarata.
- Energia non servita attribuita alla ricarica pubblica.
- Fattore di rete definitivo più recente, invece del preliminare più basso.
- **Quota biogenica del gasolio**: se `quota_biocarburante_pct` non è indicata si usa la voce di libreria `quota_bio_gasolio_it_<anno>` (quella di `anno_fattori`, altrimenti la più recente). La voce è `da_compilare` (valore null) finché non si inserisce il dato ufficiale nazionale (es. GSE, monitoraggio dell'obbligo di immissione in consumo dei biocarburanti; ISPRA, National Inventory Report, trasporto stradale) o quello dichiarato dal fornitore: non si inseriscono stime. Con la voce null il risultato resta calcolabile con quota 0% (baseline leggermente sovrastimata), riporta un'avvertenza esplicita ed è marcato `qualita_dati: "non idoneo alla verifica"`.
- **Qualità dei dati**: ogni risultato riporta `qualita_dati` (`idoneo alla verifica` | `non idoneo alla verifica`) e i motivi (`qualita_dati_motivi`): quota biogenica non valorizzata, baseline da parametro nell'ex-post.

## 8. Piano di monitoraggio (ex-post)

| Parametro | Unità | Fonte dati | Frequenza | Controlli QA/QC |
|---|---|---|---|---|
| kWh deposito | kWh | contatore MID o export sessioni CPMS (OCPP) | mensile | sessioni duplicate, energia negativa o > 500 kWh per sessione scartate e riportate |
| kWh casa | kWh | wallbox con misura, ricevute del conducente o rimborsi | mensile | coerenza kWh/km; energia mancante stimata per eccesso (§8.1) |
| kWh pubblica | kWh | fatture e app dei CPO, ricevute del conducente | mensile | coerenza kWh/km; ricevuta caricata due volte rifiutata |
| km per gruppo | km | telematica, odometri o foto mensile del contachilometri (§8.1) | mensile | gruppi mancanti o sconosciuti; per auto: contachilometri in diminuzione, oltre 1.000 km/giorno, foto mancanti oltre 45 giorni, letture corrette a mano |
| Litri benzina PHEV | L | fuel card | mensile | — |
| km/L storici di baseline | km/L | export fuel card dei 12 mesi prima del progetto | una tantum | litri negativi, km/L fuori 5–30, buchi > 45 giorni, targhe non assegnate |

**Conservazione dei registri.** Il proponente conserva i registri (export CPMS, letture dei contatori, fatture, dati telematici, fuel card, pacchetti evidenze) per almeno 5 anni dopo la fine dell'ultimo periodo di quantificazione.

Controlli automatici (`monitoring.quality_checks`): periodi sovrapposti o con buchi, consumo medio fuori 0,10-0,60 kWh/km, gruppi mancanti o non presenti nella flotta, fonte dati non indicata.

**Import sessioni.** `POST /api/v1/carbon/sessions/import` accetta l'export transazioni dei CPMS OCPP (`transactionId`, `chargeBoxId`, `idTag`, `startTimestamp`, `stopTimestamp`, `meterStart`/`meterStop` in Wh) oppure un CSV semplice con una colonna energia in kWh o Wh. Le sessioni sono attribuite al giorno di inizio.

### 8.1 Misura reale per auto: colonnine e app del conducente

Pagine `/misura` (team Y35) e `/auto` (link personale del conducente, firmato HMAC per flotta e targa); modulo `josa_core/carbon/misura_reale.py`. Due fonti, unite per auto e per mese:

1. **Sessioni delle colonnine aziendali** (export CPMS/OCPP, stesso parser dell'import sessioni). Ogni sessione è attribuita all'auto tramite il badge RFID (`idTag`) registrato nella flotta. Fonte `contatore_mid` (1%) se le colonnine hanno contatore MID, altrimenti `export_cpms` (2%). Dato misurato. Le sessioni di badge non associati a un'auto della flotta (ospiti, auto private) restano fuori dal perimetro e sono riportate nei controlli. Le sessioni già importate (stesso `transactionId`, oppure stessi inizio, badge, colonnina e kWh) non si contano due volte.
2. **App del conducente.** Una volta al mese il conducente fotografa il contachilometri; il numero è letto in automatico (Claude, modello `MISURA_MODELLO`) e confermato o corretto dal conducente; la data è quella di invio registrata dal server. Fonte `odometro_foto` (5%). Le ricevute delle ricariche pubbliche o di casa (foto o PDF) sono lette allo stesso modo: fonte `ricevute_conducente` (5%). Dato dichiarato, con la foto come evidenza (impronta SHA-256, conservata nell'archivio della flotta). Il team può inserire la lettura di partenza (km alla consegna, dal verbale) e annullare un invio sbagliato: l'originale resta nello storico.

Regole di aggregazione (tutte conservative):

- **Km.** I km di un'auto esistono solo tra due letture: la differenza tra letture consecutive è ripartita in modo uniforme sui giorni tra le due (escluso il giorno della prima). Un contachilometri in diminuzione o oltre 1.000 km/giorno esclude l'intervallo ed è segnalato come errore.
- **Stessa finestra.** Le sessioni e le ricevute di un'auto contano solo nei giorni coperti dalle sue letture, così km e kWh si riferiscono allo stesso intervallo. Quelle fuori finestra entrano nel calcolo con la foto successiva.
- **Energia non documentata.** Per ogni auto e mese l'energia attesa è km × consumo di riferimento alla presa (dell'auto, del gruppo o 0,20 kWh/km). Se l'energia documentata (colonnine + ricevute) è inferiore, la differenza si aggiunge alla ricarica domestica come stima, con fonte `rimborsi_casa_stimati` (20%): le emissioni di progetto non sono mai sottostimate per una ricevuta dimenticata.
- **Fonte del periodo.** Se in un mese c'è energia stimata, la fonte della ricarica domestica dell'intero mese è `rimborsi_casa_stimati` (la più incerta), altrimenti `ricevute_conducente`.
- **Baseline.** km/L per gruppo dalla flotta (parametro, 15%) oppure, dopo l'import della fuel card dei 12 mesi precedenti, storico misurato (4%). Solo con lo storico il risultato può essere idoneo alla verifica.

Il risultato mensile è la quantificazione ex-post standard (§5, §8) sui periodi così costruiti; la stessa richiesta è restituita (`richiesta_ex_post`) per rifarla con `/api/v1/carbon/ex-post` e per il pacchetto evidenze. Esempio (test `test_misura_reale.py`): stessa auto, stesso mese, sconto di incertezza 21% con km/L da parametro e 9% con baseline da fuel card, colonnine MID, foto del contachilometri e una ricevuta.

**Archivio.** Una cartella per flotta sotto `MISURA_DIR` (disco persistente): `flotta.json`, `eventi.jsonl` e `sessioni.jsonl` (solo aggiunte), `allegati/` (foto e ricevute nominate con la loro impronta SHA-256). L'archivio si scarica in ZIP e si può ricaricare.

## 9. Riproducibilità e verifica (ISO 14064-3)

Il pacchetto evidenze contiene:
- input completo;
- ipotesi;
- fattori con fonte e URL;
- risultato con calcolo passo-passo (anche in CSV);
- confine SSR;
- versioni di metodologia, fattori e tool;
- hash SHA-256 di input e risultato.

Lo stesso input produce sempre lo stesso risultato e lo stesso hash: la simulazione ex-ante usa un seme fisso. Le istruzioni di verifica sono nel campo `istruzioni_verifica`.

## 10. Valore economico (separato dal TCO)

`carbon.prezzo_carbonio_modalita`:
- `ets2`: CO2 fossile da carburante evitata × prezzo, dall'anno `anno_inizio_ets2` (default 2028). È un costo di cassa evitato ma indiretto: l'ETS2 grava sui fornitori di carburante e si riflette sul prezzo alla pompa.
- `ombra` / `libero`: riduzione netta × prezzo. Valore non monetario, per decisioni e rendicontazione ESG.

Il valore è mostrato come voce separata e non entra nel NPV del TCO.

## 11. Dicitura e documenti per il cliente

Sono ammesse solo due formule, definite in `methodology.py`:
- "Metodologia allineata alla ISO 14064-2, verificabile da terza parte" (`DICITURA_METODOLOGIA`): UI, risultati, report e Piano di progetto GHG; l'API la restituisce nel campo `dicitura`;
- "Riduzione delle emissioni calcolata secondo la metodologia allineata alla ISO 14064-2 e asseverata dal tecnico sottoscritto" (`DICITURA_ASSEVERAZIONE`): solo nella Relazione tecnica asseverata.

Le formule "certificato ISO", "certificazione ISO 14064" e "verificato da terza parte" non compaiono mai. Il test `test_carbon.py` (punto 14) le cerca nel codice, nella UI e nei documenti generati (PDF e Word), dove ogni riferimento alla ISO 14064 deve stare dentro una delle due formule.

**Documenti** (PDF o Word, stile dei report cliente Y35, solo con l'Accesso team Y35):
- `POST /api/v1/carbon/project-plan` → **Piano di progetto GHG** (ex-ante): descrizione del progetto, proponente e ruoli, confine SSR, baseline e alternative, metodo di quantificazione e fattori, piano di monitoraggio, gestione della qualità dei dati e conservazione dei registri (almeno 5 anni dopo l'ultimo periodo), incertezza, versioni di metodologia e fattori con gli hash.
- `POST /api/v1/carbon/relazione-asseverata` → **Relazione tecnica asseverata** (ex-post): dati del tecnico (nome, Ordine degli Ingegneri di, numero di iscrizione, polizza RC professionale con compagnia e numero), dichiarazione obbligatoria del ruolo del tecnico rispetto al progetto, perimetro, periodo, risultati, incertezza, fonti dati, hash del pacchetto evidenze, spazio per firma e timbro.

## 12. Titolarità e doppio conteggio

La richiesta (`/quantify`, `/ex-post`, Piano di progetto) accetta il blocco `proponente`: ragione sociale, P.IVA, referente, ruolo di Y35 (`consulente`), e le dichiarazioni `nessun_credito_venduto`, `nessun_altro_programma`, `titolarita_ricarica_domestica` (`azienda` | `dipendente` | `esclusa`).

- Se la ricarica domestica non è dell'azienda, con `carbon.doppio_conteggio_domestica = escludi` (default) si escludono dalla riduzione la quota di km corrispondente all'energia caricata a casa (quota dei kWh domestici sul totale) e i relativi kWh; con `segnala` il calcolo resta invariato e il rischio di doppio conteggio è riportato.
- Una dichiarazione `false` su crediti venduti o altri programmi è riportata come rischio di doppio conteggio.
- Senza blocco `proponente` il calcolo non cambia.
- Il blocco e il trattamento applicato (`doppio_conteggio`) sono nel pacchetto evidenze.

## 13. Registro delle modifiche della metodologia

| Versione | Data | Modifiche |
|---|---|---|
| 1.0.0 | 2026-10-11 | Prima versione: ER = BE − PE − LE, ex-ante dalla simulazione, ex-post da monitoraggio, import sessioni OCPP, pacchetto evidenze con hash, valore economico separato. |
| 1.1.0 | 2026-12-12 | Baseline scelta tra alternative (veicolo attuale / sostituto a combustione, `baseline_metodo`, fine contratto); baseline ex-post da storico fuel card con QA/QC; quota biogenica di libreria (`da_compilare`) e `qualita_dati`; incertezza calcolata in quadratura (IPCC Approach 1) come sconto di default; opzione `elettricita_gas` con voce CO2e `da_compilare` e motivazione quantitativa della trascurabilità di CH4/N2O; blocco proponente e doppio conteggio della ricarica domestica; Piano di progetto GHG e Relazione tecnica asseverata; seconda dicitura ammessa. Libreria fattori `2026.12-1`. |
| 1.2.0 | 2026-12-13 | Misura reale per auto (§8.1): sessioni OCPP attribuite all'auto con il badge, foto mensile del contachilometri e ricevute del conducente lette in automatico, stessa finestra per km e kWh, energia non documentata stimata per eccesso. Nuove fonti dati `odometro_foto` (5%) e `ricevute_conducente` (5%). Libreria fattori `2026.12-2` (solo le due nuove voci di incertezza). |

**Effetto sui risultati della 1.2.0.** Nessuno sui calcoli esistenti (ex-ante, stima rapida, confronto, Casi A/B/C): cambiano solo il numero di versione della metodologia e della libreria riportati nei risultati.

**Effetto sui risultati della 1.1.0.** A parità di input la riduzione lorda non cambia. La riduzione netta è più bassa perché lo sconto di incertezza calcolato sostituisce lo 0% di default: con dati dichiarati (ex-ante, km/L da parametro) è circa 20%, con dati misurati (contatore MID, telematica, storico fuel card) circa 7%. Le nuove avvertenze (quota biogenica da compilare, sostituto non indicato) non cambiano i numeri.
