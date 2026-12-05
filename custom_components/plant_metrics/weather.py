"""Weather platform for Plant & Orchard Metrics (MOS Forecast Server entries)."""

from __future__ import annotations

from typing import Any

from homeassistant.components.weather import (
    Forecast,
    WeatherEntity,
    WeatherEntityFeature,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import (
    UnitOfPrecipitationDepth,
    UnitOfPressure,
    UnitOfSpeed,
    UnitOfTemperature,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import (
    CONF_ENTRY_TYPE,
    DOMAIN,
    ENTRY_TYPE_MOS_SERVER,
    MOS_DEVICE_WEATHER,
)
from .mos_client import MosServerCoordinator, PlantMetricsMosEntity


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up standard Home Assistant weather forecast entities for MOS Server entries."""
    if entry.data.get(CONF_ENTRY_TYPE) != ENTRY_TYPE_MOS_SERVER:
        return
    coordinator: MosServerCoordinator = hass.data[DOMAIN][entry.entry_id]
    async_add_entities(
        [
            PlantMetricsMosWeatherEntity(
                coordinator, zone_key="orchard", entity_key="orchard_weather"
            ),
            PlantMetricsMosWeatherEntity(
                coordinator, zone_key="container", entity_key="container_weather"
            ),
        ]
    )


class PlantMetricsMosWeatherEntity(PlantMetricsMosEntity, WeatherEntity):
    """Standard Home Assistant WeatherEntity backed by calibrated LightGBM MOS forecasts."""

    _attr_native_temperature_unit = UnitOfTemperature.CELSIUS
    _attr_native_precipitation_unit = UnitOfPrecipitationDepth.MILLIMETERS
    _attr_native_pressure_unit = UnitOfPressure.HPA
    _attr_native_wind_speed_unit = UnitOfSpeed.METERS_PER_SECOND
    _attr_supported_features = (
        WeatherEntityFeature.FORECAST_DAILY | WeatherEntityFeature.FORECAST_HOURLY
    )

    def __init__(
        self, coordinator: MosServerCoordinator, zone_key: str, entity_key: str
    ) -> None:
        super().__init__(coordinator, MOS_DEVICE_WEATHER, entity_key)
        self._zone_key = zone_key

    def _zone_data(self) -> dict[str, Any]:
        return ((self.coordinator.data or {}).get("weather") or {}).get(self._zone_key) or {}

    def _current(self) -> dict[str, Any]:
        return self._zone_data().get("current") or {}

    @property
    def condition(self) -> str | None:
        return self._current().get("condition")

    @property
    def native_temperature(self) -> float | None:
        return self._current().get("temperature")

    @property
    def native_dew_point(self) -> float | None:
        return self._current().get("dew_point")

    @property
    def humidity(self) -> float | None:
        return self._current().get("humidity")

    @property
    def native_pressure(self) -> float | None:
        return self._current().get("pressure")

    @property
    def native_wind_speed(self) -> float | None:
        return self._current().get("wind_speed")

    @property
    def native_wind_gust_speed(self) -> float | None:
        return self._current().get("wind_gust_speed")

    @property
    def wind_bearing(self) -> float | str | None:
        return self._current().get("wind_bearing")

    @property
    def uv_index(self) -> float | None:
        return self._current().get("uv_index")

    @property
    def cloud_coverage(self) -> float | None:
        return self._current().get("cloud_coverage")

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        cur = self._current()
        attrs: dict[str, Any] = {"wet_bulb_c": cur.get("wet_bulb")}
        if "container_soil_temp_c" in cur:
            attrs["container_soil_temp_c"] = cur.get("container_soil_temp_c")
        attrs["generated_at_utc"] = (self.coordinator.data or {}).get("generated_at_utc")
        return attrs

    async def async_forecast_daily(self) -> list[Forecast] | None:
        return self._zone_data().get("daily") or []

    async def async_forecast_hourly(self) -> list[Forecast] | None:
        return self._zone_data().get("hourly") or []
