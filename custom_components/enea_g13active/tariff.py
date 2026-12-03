"""Stawki taryfowe Enea dla grupy G13active – stan na 3 grudnia 2026 r.

Źródła:
* dystrybucja – Taryfa dla usług dystrybucji energii elektrycznej ENEA Operator
  sp. z o.o. na 2026 r. (tabela 7.6 i stawki opłat), obowiązuje do 31.12.2026;
* energia – Taryfa dla energii elektrycznej Enea S.A. na 2026 r. zatwierdzona
  przez Prezesa URE: ta sama cena we wszystkich trzech strefach G13active.

Jeśli masz inną ofertę sprzedawcy (np. cennik z różnymi cenami energii
w strefach), wpisz własne ceny w liczbach „Cena zakupu – …".

Po zmianie taryfy wystarczy poprawić wartości w tym pliku.
"""

from __future__ import annotations

from datetime import date

from .zones import Zone

VALID_UNTIL = date(2026, 12, 31)
VAT = 0.23

# --- dystrybucja, zł/kWh netto -------------------------------------------
NETWORK_VARIABLE_NET = {
    Zone.POBOR: 0.0730,
    Zone.POZOSTALE: 0.2456,
    Zone.OGRANICZANIE: 0.3032,
}
QUALITY_NET = 0.0332  # stawka jakościowa (od 1 lutego 2026 r.)
RES_FEE_NET = 0.0073  # opłata OZE, 7,30 zł/MWh
COGENERATION_FEE_NET = 0.0030  # opłata kogeneracyjna, 3,00 zł/MWh

# --- energia, zł/kWh (z akcyzą) ------------------------------------------
ENERGY_NET = 0.5030
ENERGY_GROSS = 0.6187

# Opłaty niezależne od pory i ilości poboru (nie wpływają na decyzje):
# składnik stały stawki sieciowej, opłata abonamentowa oraz opłata mocowa,
# która w gospodarstwach domowych jest miesięcznym ryczałtem.

# --- sprzedaż energii (net-billing) --------------------------------------
# Wartość energii wprowadzonej do sieci trafia do depozytu prosumenckiego
# powiększona o współczynnik 1,23; przy ujemnej cenie rynkowej wynosi 0.
DEPOSIT_FACTOR = 1.23


def distribution_gross(zone: Zone) -> float:
    """Zmienne opłaty dystrybucyjne brutto za 1 kWh w danej strefie."""
    net = (
        NETWORK_VARIABLE_NET[zone]
        + QUALITY_NET
        + RES_FEE_NET
        + COGENERATION_FEE_NET
    )
    return net * (1 + VAT)


def buy_price_gross(zone: Zone) -> float:
    """Łączny koszt 1 kWh pobranej z sieci (energia + dystrybucja), brutto."""
    return round(ENERGY_GROSS + distribution_gross(zone), 3)


def default_buy_prices() -> dict[Zone, float]:
    return {zone: buy_price_gross(zone) for zone in Zone}


def breakdown(zone: Zone) -> dict[str, float]:
    """Składniki ceny zakupu do pokazania w atrybutach."""
    return {
        "energia_brutto": ENERGY_GROSS,
        "dystrybucja_zmienna_brutto": round(distribution_gross(zone), 4),
        "w_tym_stawka_sieciowa_netto": NETWORK_VARIABLE_NET[zone],
        "w_tym_jakosciowa_oze_kogeneracja_netto": round(
            QUALITY_NET + RES_FEE_NET + COGENERATION_FEE_NET, 4
        ),
        "razem_brutto": buy_price_gross(zone),
    }
