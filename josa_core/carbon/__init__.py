"""Carbon Accounting: quantificazione della riduzione di emissioni GHG ottenuta
con l'elettrificazione della flotta.

Metodologia allineata alla ISO 14064-2 (quantificazione a livello di progetto),
verificabile da terza parte. Vedi docs/carbon_methodology.md.
"""

from .methodology import DICITURA_ASSEVERAZIONE, DICITURA_METODOLOGIA, FORMULE_VIETATE, METODOLOGIA_VERSIONE
from .factors import FactorLibrary, load_default_library
from .quantify import (
    CarbonAssumptions,
    GroupActivity,
    EnergyActivity,
    quantify,
    activities_from_groups,
    energy_from_kpi,
    QUALITA_IDONEA,
    QUALITA_NON_IDONEA,
)

__all__ = [
    "DICITURA_METODOLOGIA",
    "DICITURA_ASSEVERAZIONE",
    "FORMULE_VIETATE",
    "QUALITA_IDONEA",
    "QUALITA_NON_IDONEA",
    "METODOLOGIA_VERSIONE",
    "FactorLibrary",
    "load_default_library",
    "CarbonAssumptions",
    "GroupActivity",
    "EnergyActivity",
    "quantify",
    "activities_from_groups",
    "energy_from_kpi",
]
