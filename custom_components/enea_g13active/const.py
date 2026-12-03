"""Stałe integracji Enea G13active – zarządca energii."""

from __future__ import annotations

from .tariff import DEPOSIT_FACTOR, buy_price_gross
from .zones import Zone

DOMAIN = "enea_g13active"

# --- konfiguracja (config flow) -------------------------------------------
CONF_FORECAST_TOMORROW = "forecast_tomorrow_entity"
CONF_FORECAST_TODAY = "forecast_today_entity"
CONF_SOC_ENTITY = "battery_soc_entity"
CONF_CAPACITY = "battery_capacity_kwh"
CONF_RCE_ENTITY = "rce_price_entity"
CONF_LOADS = "managed_loads"
CONF_LOAD_ENERGY = "load_energy_entity"
CONF_INVERTER_TYPE = "inverter_type"
CONF_INVERTER_PREFIX = "inverter_prefix"
CONF_METER_WINTER_TIME = "meter_on_winter_time"

INVERTER_DEYE = "deye_solarman"
INVERTER_NONE = "none"

DEFAULT_CAPACITY = 17.6
DEFAULT_PREFIX = "inverter"

# --- ustawienia zmieniane z poziomu encji ---------------------------------
SET_ENABLED = "enabled"
SET_SELL = "sell_enabled"
SET_DAILY_LOAD = "daily_load_kwh"
SET_FORECAST_FACTOR = "forecast_factor_pct"
SET_MIN_SOC = "min_soc"
SET_SELL_PRICE = "sell_min_price"
SET_LOAD_MARGIN = "load_margin_pct"
SET_SELL_POWER = "sell_power_kw"
SET_PRICE_CHEAP = "price_cheap"
SET_PRICE_NEUTRAL = "price_neutral"
SET_PRICE_EXPENSIVE = "price_expensive"
SET_SELL_FACTOR = "sell_factor_pct"
SET_EFFICIENCY = "efficiency_pct"
SET_GRID_CHARGE_POWER = "grid_charge_kw"
SET_RCEM = "rcem_price"

DEFAULT_SETTINGS: dict[str, float | bool] = {
    SET_ENABLED: False,
    SET_SELL: False,
    SET_DAILY_LOAD: 15.0,
    SET_FORECAST_FACTOR: 80.0,
    SET_MIN_SOC: 15.0,
    SET_SELL_PRICE: 0.0,
    SET_LOAD_MARGIN: 10.0,
    SET_SELL_POWER: 5.0,
    # ceny zakupu brutto (energia + dystrybucja), zł/kWh – z taryf Enea, patrz tariff.py
    SET_PRICE_CHEAP: buy_price_gross(Zone.POBOR),
    SET_PRICE_NEUTRAL: buy_price_gross(Zone.POZOSTALE),
    SET_PRICE_EXPENSIVE: buy_price_gross(Zone.OGRANICZANIE),
    # depozyt prosumencki = cena rynkowa × 1,23
    SET_SELL_FACTOR: DEPOSIT_FACTOR * 100,
    # 0 = rozliczenie po godzinowej cenie RCE; > 0 = stała miesięczna cena RCEm
    SET_RCEM: 0.0,
    SET_EFFICIENCY: 90.0,
    SET_GRID_CHARGE_POWER: 2.0,
}

# --- falownik Deye / Sunsynk przez Solarman --------------------------------
DEYE_PROGRAMS = (1, 2, 3, 4, 5, 6)
DEYE_SELLING_MODE = "Selling First"

UPDATE_MINUTES = 5
HISTORY_DAYS = 400
PRICE_REFRESH_MINUTES = 60
STORAGE_VERSION = 1

# wartości domyślne z wersji 2.0, zastępowane jednorazowo stawkami z taryfy
OLD_DEFAULTS: dict[str, float] = {
    SET_PRICE_CHEAP: 0.69,
    SET_PRICE_NEUTRAL: 0.90,
    SET_PRICE_EXPENSIVE: 0.97,
    SET_SELL_FACTOR: 100.0,
}
DEFAULTS_VERSION = 2
