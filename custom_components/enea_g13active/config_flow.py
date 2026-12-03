"""Konfiguracja integracji z poziomu interfejsu Home Assistant."""

from __future__ import annotations

from typing import Any

import voluptuous as vol

from homeassistant.config_entries import (
    ConfigEntry,
    ConfigFlow,
    ConfigFlowResult,
    OptionsFlow,
)
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import selector

from .const import (
    CONF_CAPACITY,
    CONF_FORECAST_TODAY,
    CONF_FORECAST_TOMORROW,
    CONF_INVERTER_PREFIX,
    CONF_INVERTER_TYPE,
    CONF_LOAD_ENERGY,
    CONF_LOADS,
    CONF_METER_WINTER_TIME,
    CONF_RCE_ENTITY,
    CONF_SOC_ENTITY,
    DEFAULT_CAPACITY,
    DEFAULT_PREFIX,
    DOMAIN,
    INVERTER_DEYE,
    INVERTER_NONE,
)
from .inverter import missing_deye_entities

_OPTIONAL_KEYS = (
    CONF_FORECAST_TODAY,
    CONF_LOAD_ENERGY,
    CONF_RCE_ENTITY,
    CONF_LOADS,
    CONF_INVERTER_PREFIX,
)


def _schema() -> vol.Schema:
    sensor = selector.EntitySelector(selector.EntitySelectorConfig(domain="sensor"))
    return vol.Schema(
        {
            vol.Required(CONF_FORECAST_TOMORROW): sensor,
            vol.Optional(CONF_FORECAST_TODAY): sensor,
            vol.Required(CONF_SOC_ENTITY): sensor,
            vol.Required(CONF_CAPACITY, default=DEFAULT_CAPACITY): selector.NumberSelector(
                selector.NumberSelectorConfig(
                    min=1,
                    max=500,
                    step=0.1,
                    unit_of_measurement="kWh",
                    mode=selector.NumberSelectorMode.BOX,
                )
            ),
            vol.Optional(CONF_LOAD_ENERGY): sensor,
            vol.Required(CONF_INVERTER_TYPE, default=INVERTER_DEYE): selector.SelectSelector(
                selector.SelectSelectorConfig(
                    options=[INVERTER_DEYE, INVERTER_NONE],
                    translation_key="inverter_type",
                    mode=selector.SelectSelectorMode.LIST,
                )
            ),
            vol.Optional(CONF_INVERTER_PREFIX, default=DEFAULT_PREFIX): selector.TextSelector(),
            vol.Optional(CONF_RCE_ENTITY): sensor,
            vol.Optional(CONF_LOADS): selector.EntitySelector(
                selector.EntitySelectorConfig(
                    domain=["switch", "input_boolean"], multiple=True
                )
            ),
            vol.Required(CONF_METER_WINTER_TIME, default=False): selector.BooleanSelector(),
        }
    )


def _clean(user_input: dict[str, Any]) -> dict[str, Any]:
    data = dict(user_input)
    prefix = str(data.get(CONF_INVERTER_PREFIX) or DEFAULT_PREFIX).strip().lower()
    for domain in ("sensor.", "number.", "select.", "switch."):
        prefix = prefix.removeprefix(domain)
    data[CONF_INVERTER_PREFIX] = prefix.strip("_") or DEFAULT_PREFIX
    return data


def _validate(
    hass: HomeAssistant, data: dict[str, Any]
) -> tuple[dict[str, str], dict[str, str]]:
    errors: dict[str, str] = {}
    placeholders = {"missing": ""}
    if data.get(CONF_INVERTER_TYPE) == INVERTER_DEYE:
        missing = missing_deye_entities(hass, data[CONF_INVERTER_PREFIX])
        if missing:
            errors[CONF_INVERTER_PREFIX] = "inverter_entities_missing"
            placeholders["missing"] = ", ".join(missing[:3])
    return errors, placeholders


class G13ConfigFlow(ConfigFlow, domain=DOMAIN):
    """Pierwsza konfiguracja."""

    VERSION = 1

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        errors: dict[str, str] = {}
        placeholders = {"missing": ""}
        if user_input is not None:
            data = _clean(user_input)
            errors, placeholders = _validate(self.hass, data)
            if not errors:
                await self.async_set_unique_id(DOMAIN)
                self._abort_if_unique_id_configured()
                return self.async_create_entry(title="Enea G13active", data=data)
        return self.async_show_form(
            step_id="user",
            data_schema=self.add_suggested_values_to_schema(_schema(), user_input or {}),
            errors=errors,
            description_placeholders=placeholders,
        )

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: ConfigEntry) -> OptionsFlow:
        return G13OptionsFlow()


class G13OptionsFlow(OptionsFlow):
    """Zmiana konfiguracji po instalacji."""

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        errors: dict[str, str] = {}
        placeholders = {"missing": ""}
        current = {**self.config_entry.data, **self.config_entry.options}
        if user_input is not None:
            data = _clean(user_input)
            for key in _OPTIONAL_KEYS:
                data.setdefault(key, None)
            errors, placeholders = _validate(self.hass, data)
            if not errors:
                return self.async_create_entry(title="", data=data)
            current = data
        suggested = {key: value for key, value in current.items() if value is not None}
        return self.async_show_form(
            step_id="init",
            data_schema=self.add_suggested_values_to_schema(_schema(), suggested),
            errors=errors,
            description_placeholders=placeholders,
        )
