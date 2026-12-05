"""MOS Forecast, Verification, Agronomic Hazard & Seasonal Climate Server Coordinator and Entity Specs."""

from __future__ import annotations

import datetime as dt
import logging
import math
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from homeassistant.components.binary_sensor import (
    BinarySensorDeviceClass,
    BinarySensorEntityDescription,
)
from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntityDescription,
    SensorStateClass,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import (
    PERCENTAGE,
    UnitOfLength,
    UnitOfPrecipitationDepth,
    UnitOfPressure,
    UnitOfSpeed,
    UnitOfTemperature,
    UnitOfTime,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.device_registry import DeviceEntryType, DeviceInfo
from homeassistant.helpers.update_coordinator import (
    CoordinatorEntity,
    DataUpdateCoordinator,
    UpdateFailed,
)

from .const import (
    CONF_BENCHMARK_WEATHER_ENTITY,
    CONF_HUMIDITY_ENTITY,
    CONF_MOS_API_TOKEN,
    CONF_MOS_SCAN_INTERVAL_MIN,
    CONF_MOS_SERVER_URL,
    CONF_PRESSURE_ENTITY,
    CONF_PRIMARY_DEWPOINT_ENTITY,
    CONF_PRIMARY_WIND_DIR_ENTITY,
    CONF_RAIN_DAILY_ENTITY,
    CONF_SECONDARY_HUMIDITY_ENTITY,
    CONF_SECONDARY_SOIL_TEMP_ENTITIES,
    CONF_SECONDARY_TEMP_ENTITY,
    CONF_SECONDARY_WIND_GUST_ENTITY,
    CONF_SECONDARY_WIND_SPEED_ENTITY,
    CONF_SITE_NAME,
    CONF_SOLAR_RAD_ENTITY,
    CONF_TEMP_ENTITY,
    CONF_UV_ENTITY,
    CONF_WIND_GUST_ENTITY,
    CONF_WIND_SPEED_ENTITY,
    DEFAULT_MOS_SCAN_INTERVAL_MIN,
    DOMAIN,
    MOS_DEVICE_HAZARDS,
    MOS_DEVICE_SEASONAL,
    MOS_DEVICE_VERIFICATION,
    MOS_DEVICE_WEATHER,
)

_LOGGER = logging.getLogger(__name__)


class MosServerCoordinator(DataUpdateCoordinator[dict[str, Any]]):
    """Sync live station observations to an Agro Weather MOS server and retrieve forecasts, errors, hazards, and seasonal outlooks."""

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry) -> None:
        self.entry = entry
        cfg = {**entry.data, **entry.options}
        self.site_name: str = str(cfg.get(CONF_SITE_NAME, "Orchard")).strip() or "Orchard"
        self.server_url: str = str(cfg.get(CONF_MOS_SERVER_URL, "")).rstrip("/")
        self.api_token: str = str(cfg.get(CONF_MOS_API_TOKEN, "")).strip()
        scan_min = max(2, int(cfg.get(CONF_MOS_SCAN_INTERVAL_MIN, DEFAULT_MOS_SCAN_INTERVAL_MIN)))
        self._last_benchmark_push_ts: float = 0.0

        super().__init__(
            hass,
            _LOGGER,
            name=f"{DOMAIN}_mos_{entry.entry_id}",
            update_interval=dt.timedelta(minutes=scan_min),
        )

    def _cfg(self) -> dict[str, Any]:
        return {**self.entry.data, **self.entry.options}

    def _headers(self) -> dict[str, str]:
        hdrs = {"Content-Type": "application/json"}
        if self.api_token:
            hdrs["X-API-Token"] = self.api_token
        return hdrs

    def _read_float(self, entity_id: str | None) -> float | None:
        if not entity_id:
            return None
        st = self.hass.states.get(entity_id)
        if st is None or st.state in ("unknown", "unavailable", "", None):
            return None
        try:
            v = float(st.state)
            return v if math.isfinite(v) else None
        except (ValueError, TypeError):
            return None

    def _read_speed_ms(self, entity_id: str | None) -> float | None:
        val = self._read_float(entity_id)
        if val is None or not entity_id:
            return None
        st = self.hass.states.get(entity_id)
        unit = (st.attributes.get("unit_of_measurement") or "").lower() if st else ""
        if unit in ("km/h", "kmh", "kph"):
            return round(val / 3.6, 3)
        if unit in ("mph", "mi/h"):
            return round(val * 0.44704, 3)
        return val

    def _collect_station_pings(self) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
        cfg = self._cfg()
        primary = {
            "temp_c": self._read_float(cfg.get(CONF_TEMP_ENTITY)),
            "humidity_pct": self._read_float(cfg.get(CONF_HUMIDITY_ENTITY)),
            "dewpoint_c": self._read_float(cfg.get(CONF_PRIMARY_DEWPOINT_ENTITY)),
            "pressure_abs_hpa": self._read_float(cfg.get(CONF_PRESSURE_ENTITY)),
            "wind_speed_ms": self._read_speed_ms(cfg.get(CONF_WIND_SPEED_ENTITY)),
            "wind_gust_ms": self._read_speed_ms(cfg.get(CONF_WIND_GUST_ENTITY)),
            "wind_dir_deg": self._read_float(cfg.get(CONF_PRIMARY_WIND_DIR_ENTITY)),
            "solar_wm2": self._read_float(cfg.get(CONF_SOLAR_RAD_ENTITY)),
            "uv_index": self._read_float(cfg.get(CONF_UV_ENTITY)),
            "daily_rain_mm": self._read_float(cfg.get(CONF_RAIN_DAILY_ENTITY)),
        }
        has_primary = any(v is not None for v in primary.values())

        soil_entities = cfg.get(CONF_SECONDARY_SOIL_TEMP_ENTITIES) or []
        if isinstance(soil_entities, str):
            soil_entities = [soil_entities]
        soil_vals = [v for eid in soil_entities if (v := self._read_float(eid)) is not None]
        soil_avg = round(sum(soil_vals) / len(soil_vals), 2) if soil_vals else None

        secondary = {
            "temp_c": self._read_float(cfg.get(CONF_SECONDARY_TEMP_ENTITY)),
            "humidity_pct": self._read_float(cfg.get(CONF_SECONDARY_HUMIDITY_ENTITY)),
            "wind_speed_ms": self._read_speed_ms(cfg.get(CONF_SECONDARY_WIND_SPEED_ENTITY)),
            "wind_gust_ms": self._read_speed_ms(cfg.get(CONF_SECONDARY_WIND_GUST_ENTITY)),
            "soil_temp_c": soil_avg,
        }
        has_secondary = any(v is not None for v in secondary.values())
        return (primary if has_primary else None), (secondary if has_secondary else None)

    async def _collect_benchmark_forecasts(self) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        """Fetch hourly & daily forecasts from an external HA weather entity (e.g., Google Weather) for fusion & verification."""
        now = time.monotonic()
        if self._last_benchmark_push_ts > 0 and (now - self._last_benchmark_push_ts) < 1500:
            return [], []

        bench_eid = self._cfg().get(CONF_BENCHMARK_WEATHER_ENTITY)
        if not bench_eid or self.hass.states.get(bench_eid) is None:
            return [], []

        hourly_fcst: list[dict[str, Any]] = []
        daily_fcst: list[dict[str, Any]] = []
        for ftype in ("hourly", "daily"):
            try:
                resp = await self.hass.services.async_call(
                    "weather",
                    "get_forecasts",
                    {"entity_id": bench_eid, "type": ftype},
                    blocking=True,
                    return_response=True,
                )
                if isinstance(resp, dict) and bench_eid in resp:
                    fcsts = resp[bench_eid].get("forecast") or []
                    if isinstance(fcsts, list):
                        if ftype == "hourly":
                            hourly_fcst = fcsts
                        else:
                            daily_fcst = fcsts
            except Exception as exc:
                _LOGGER.debug("External %s forecast fetch skipped (%s): %s", ftype, bench_eid, exc)

        if hourly_fcst or daily_fcst:
            self._last_benchmark_push_ts = now
        return hourly_fcst, daily_fcst

    async def _async_update_data(self) -> dict[str, Any]:
        primary_obs, secondary_obs = self._collect_station_pings()
        ext_hourly, ext_daily = await self._collect_benchmark_forecasts()

        payload = {
            "orchard_obs": primary_obs,
            "container_obs": secondary_obs,
            "google_hourly_forecast": ext_hourly,
            "google_daily_forecast": ext_daily,
        }

        session = async_get_clientsession(self.hass)
        try:
            async with session.post(
                f"{self.server_url}/api/v1/sync",
                json=payload,
                headers=self._headers(),
                timeout=45,
            ) as resp:
                if resp.status != 200:
                    body = await resp.text()
                    raise UpdateFailed(f"MOS server HTTP {resp.status}: {body[:200]}")
                return await resp.json()
        except UpdateFailed:
            raise
        except Exception as exc:
            raise UpdateFailed(f"Cannot reach MOS server at {self.server_url}: {exc}") from exc

    async def async_trigger_refresh(self) -> None:
        session = async_get_clientsession(self.hass)
        async with session.post(f"{self.server_url}/api/v1/refresh", headers=self._headers(), timeout=90) as resp:
            if resp.status == 200:
                self.async_set_updated_data(await resp.json())

    async def async_trigger_retrain(self) -> None:
        session = async_get_clientsession(self.hass)
        async with session.post(f"{self.server_url}/api/v1/retrain", headers=self._headers(), timeout=300) as resp:
            resp.raise_for_status()
        await self.async_request_refresh()


def build_mos_device_info(coordinator: MosServerCoordinator, group: str) -> DeviceInfo:
    """Create one of the 4 strictly separated Home Assistant Devices for a MOS server entry."""
    entry_id = coordinator.entry.entry_id
    site = coordinator.site_name

    if group == MOS_DEVICE_WEATHER:
        return DeviceInfo(
            identifiers={(DOMAIN, f"{entry_id}_mos_weather")},
            name=f"{site} MOS Weather",
            manufacturer="Plant & Orchard Metrics",
            model="Calibrated Multi-Model MOS Weather Forecast",
            entry_type=DeviceEntryType.SERVICE,
            configuration_url=coordinator.server_url,
        )

    if group == MOS_DEVICE_VERIFICATION:
        return DeviceInfo(
            identifiers={(DOMAIN, f"{entry_id}_mos_verification")},
            name=f"{site} Forecast Accuracy & Errors",
            manufacturer="Plant & Orchard Metrics",
            model="Forecast vs. Actual Verification Ledger",
            entry_type=DeviceEntryType.SERVICE,
            configuration_url=coordinator.server_url,
        )

    if group == MOS_DEVICE_SEASONAL:
        return DeviceInfo(
            identifiers={(DOMAIN, f"{entry_id}_mos_seasonal")},
            name=f"{site} Seasonal Climate Outlook",
            manufacturer="Plant & Orchard Metrics",
            model="ECMWF SEAS5 + 30-Yr Local QDM Seasonal Predictor",
            entry_type=DeviceEntryType.SERVICE,
            configuration_url=coordinator.server_url,
        )

    return DeviceInfo(
        identifiers={(DOMAIN, f"{entry_id}_mos_hazards")},
        name=f"{site} Adverse Weather Hazards",
        manufacturer="Plant & Orchard Metrics",
        model="Agronomic Frost, Wind, Desiccation & Storm Nowcast",
        entry_type=DeviceEntryType.SERVICE,
        configuration_url=coordinator.server_url,
    )


class PlantMetricsMosEntity(CoordinatorEntity[MosServerCoordinator]):
    """Base entity bound to one of the 4 separated MOS Forecast devices."""

    _attr_has_entity_name = True

    def __init__(self, coordinator: MosServerCoordinator, group: str, key: str) -> None:
        super().__init__(coordinator)
        self._group = group
        self._key = key
        self._attr_unique_id = f"{coordinator.entry.entry_id}_{group}_{key}"
        self._attr_translation_key = key
        self._attr_device_info = build_mos_device_info(coordinator, group)


@dataclass(frozen=True, kw_only=True)
class MosSensorSpec(SensorEntityDescription):
    """Describe a MOS Verification, Hazard, or Seasonal sensor."""

    device_group: str
    section: str
    value_key: str
    attrs_fn: Callable[[dict[str, Any]], dict[str, Any]] | None = None


@dataclass(frozen=True, kw_only=True)
class MosBinarySensorSpec(BinarySensorEntityDescription):
    """Describe a MOS Drift, Hazard, or Seasonal Drought binary sensor."""

    device_group: str
    section: str
    value_key: str
    attrs_fn: Callable[[dict[str, Any]], dict[str, Any]] | None = None


MOS_VERIFICATION_SENSORS: tuple[MosSensorSpec, ...] = (
    MosSensorSpec(
        key="current_temp_error_24h_c",
        device_group=MOS_DEVICE_VERIFICATION,
        section="verification",
        value_key="current_temp_error_24h_c",
        native_unit_of_measurement=UnitOfTemperature.CELSIUS,
        device_class=SensorDeviceClass.TEMPERATURE_DELTA,
        state_class=SensorStateClass.MEASUREMENT,
        icon="mdi:thermometer-alert",
    ),
    MosSensorSpec(
        key="last_night_tmin_error_c",
        device_group=MOS_DEVICE_VERIFICATION,
        section="verification",
        value_key="last_night_tmin_error_c",
        native_unit_of_measurement=UnitOfTemperature.CELSIUS,
        device_class=SensorDeviceClass.TEMPERATURE_DELTA,
        state_class=SensorStateClass.MEASUREMENT,
        icon="mdi:snowflake-thermometer",
    ),
    MosSensorSpec(
        key="mae_temp_24h_7d_c",
        device_group=MOS_DEVICE_VERIFICATION,
        section="verification",
        value_key="mae_temp_24h_7d_c",
        native_unit_of_measurement=UnitOfTemperature.CELSIUS,
        device_class=SensorDeviceClass.TEMPERATURE_DELTA,
        state_class=SensorStateClass.MEASUREMENT,
        icon="mdi:chart-bell-curve-cumulative",
        attrs_fn=lambda d: {
            "verified_hours_7d": d.get("verified_hours_7d"),
            "verified_hours_30d": d.get("verified_hours_30d"),
            "raw_nwp_mae_24h_7d_c": d.get("raw_nwp_mae_24h_7d_c"),
            "external_mae_24h_7d_c": d.get("google_mae_24h_7d_c"),
        },
    ),
    MosSensorSpec(
        key="rmse_temp_24h_7d_c",
        device_group=MOS_DEVICE_VERIFICATION,
        section="verification",
        value_key="rmse_temp_24h_7d_c",
        native_unit_of_measurement=UnitOfTemperature.CELSIUS,
        device_class=SensorDeviceClass.TEMPERATURE_DELTA,
        state_class=SensorStateClass.MEASUREMENT,
        icon="mdi:sigma",
    ),
    MosSensorSpec(
        key="bias_temp_24h_7d_c",
        device_group=MOS_DEVICE_VERIFICATION,
        section="verification",
        value_key="bias_temp_24h_7d_c",
        native_unit_of_measurement=UnitOfTemperature.CELSIUS,
        device_class=SensorDeviceClass.TEMPERATURE_DELTA,
        state_class=SensorStateClass.MEASUREMENT,
        icon="mdi:scale-balance",
    ),
    MosSensorSpec(
        key="mae_temp_72h_7d_c",
        device_group=MOS_DEVICE_VERIFICATION,
        section="verification",
        value_key="mae_temp_72h_7d_c",
        native_unit_of_measurement=UnitOfTemperature.CELSIUS,
        device_class=SensorDeviceClass.TEMPERATURE_DELTA,
        state_class=SensorStateClass.MEASUREMENT,
        icon="mdi:calendar-range",
    ),
    MosSensorSpec(
        key="mae_tmin_7d_c",
        device_group=MOS_DEVICE_VERIFICATION,
        section="verification",
        value_key="mae_tmin_7d_c",
        native_unit_of_measurement=UnitOfTemperature.CELSIUS,
        device_class=SensorDeviceClass.TEMPERATURE_DELTA,
        state_class=SensorStateClass.MEASUREMENT,
        icon="mdi:thermometer-chevron-down",
    ),
    MosSensorSpec(
        key="mae_wind_24h_7d_ms",
        device_group=MOS_DEVICE_VERIFICATION,
        section="verification",
        value_key="mae_wind_24h_7d_ms",
        native_unit_of_measurement=UnitOfSpeed.METERS_PER_SECOND,
        state_class=SensorStateClass.MEASUREMENT,
        icon="mdi:weather-windy",
    ),
    MosSensorSpec(
        key="mae_container_soil_7d_c",
        device_group=MOS_DEVICE_VERIFICATION,
        section="verification",
        value_key="mae_container_soil_7d_c",
        native_unit_of_measurement=UnitOfTemperature.CELSIUS,
        device_class=SensorDeviceClass.TEMPERATURE_DELTA,
        state_class=SensorStateClass.MEASUREMENT,
        icon="mdi:pot-outline",
    ),
    MosSensorSpec(
        key="rain_brier_30d",
        device_group=MOS_DEVICE_VERIFICATION,
        section="verification",
        value_key="rain_brier_30d",
        state_class=SensorStateClass.MEASUREMENT,
        icon="mdi:weather-rainy",
    ),
    MosSensorSpec(
        key="p10_p90_coverage_7d_pct",
        device_group=MOS_DEVICE_VERIFICATION,
        section="verification",
        value_key="p10_p90_coverage_7d_pct",
        native_unit_of_measurement=PERCENTAGE,
        state_class=SensorStateClass.MEASUREMENT,
        icon="mdi:arrow-expand-vertical",
    ),
    MosSensorSpec(
        key="skill_vs_raw_nwp_pct",
        device_group=MOS_DEVICE_VERIFICATION,
        section="verification",
        value_key="skill_vs_raw_nwp_pct",
        native_unit_of_measurement=PERCENTAGE,
        state_class=SensorStateClass.MEASUREMENT,
        icon="mdi:trophy-outline",
        attrs_fn=lambda d: {
            "raw_nwp_mae_24h_7d_c": d.get("raw_nwp_mae_24h_7d_c"),
            "mos_mae_24h_7d_c": d.get("mae_temp_24h_7d_c"),
            "model_last_trained_utc": d.get("model_last_trained_utc"),
            "model_training_samples": d.get("model_training_samples"),
        },
    ),
    MosSensorSpec(
        key="skill_vs_google_pct",
        device_group=MOS_DEVICE_VERIFICATION,
        section="verification",
        value_key="skill_vs_google_pct",
        native_unit_of_measurement=PERCENTAGE,
        state_class=SensorStateClass.MEASUREMENT,
        icon="mdi:cloud-check-outline",
        attrs_fn=lambda d: {
            "external_mae_24h_7d_c": d.get("google_mae_24h_7d_c"),
            "mos_mae_24h_7d_c": d.get("mae_temp_24h_7d_c"),
        },
    ),
)


MOS_HAZARD_SENSORS: tuple[MosSensorSpec, ...] = (
    MosSensorSpec(
        key="frost_prob_24h_pct",
        device_group=MOS_DEVICE_HAZARDS,
        section="hazards",
        value_key="frost_prob_24h_pct",
        native_unit_of_measurement=PERCENTAGE,
        state_class=SensorStateClass.MEASUREMENT,
        icon="mdi:snowflake-alert",
    ),
    MosSensorSpec(
        key="frost_prob_72h_pct",
        device_group=MOS_DEVICE_HAZARDS,
        section="hazards",
        value_key="frost_prob_72h_pct",
        native_unit_of_measurement=PERCENTAGE,
        state_class=SensorStateClass.MEASUREMENT,
        icon="mdi:snowflake-alert",
        attrs_fn=lambda d: {
            "frost_onset_72h": d.get("frost_onset_72h"),
            "min_temp_72h_c": d.get("orchard_min_temp_72h_c"),
            "hard_freeze_prob_7d_pct": d.get("hard_freeze_prob_7d_pct"),
        },
    ),
    MosSensorSpec(
        key="severe_frost_prob_72h_pct",
        device_group=MOS_DEVICE_HAZARDS,
        section="hazards",
        value_key="severe_frost_prob_72h_pct",
        native_unit_of_measurement=PERCENTAGE,
        state_class=SensorStateClass.MEASUREMENT,
        icon="mdi:snowflake-melt",
    ),
    MosSensorSpec(
        key="orchard_min_temp_7d_c",
        device_group=MOS_DEVICE_HAZARDS,
        section="hazards",
        value_key="orchard_min_temp_7d_c",
        native_unit_of_measurement=UnitOfTemperature.CELSIUS,
        device_class=SensorDeviceClass.TEMPERATURE,
        state_class=SensorStateClass.MEASUREMENT,
        icon="mdi:thermometer-minus",
        attrs_fn=lambda d: {
            "p10_tail_7d_c": d.get("orchard_min_temp_7d_p10_c"),
            "min_temp_15d_c": d.get("orchard_min_temp_15d_c"),
        },
    ),
    MosSensorSpec(
        key="orchard_min_wetbulb_72h_c",
        device_group=MOS_DEVICE_HAZARDS,
        section="hazards",
        value_key="orchard_min_wetbulb_72h_c",
        native_unit_of_measurement=UnitOfTemperature.CELSIUS,
        device_class=SensorDeviceClass.TEMPERATURE,
        state_class=SensorStateClass.MEASUREMENT,
        icon="mdi:water-thermometer-outline",
    ),
    MosSensorSpec(
        key="container_pot_min_temp_72h_c",
        device_group=MOS_DEVICE_HAZARDS,
        section="hazards",
        value_key="container_pot_min_temp_72h_c",
        native_unit_of_measurement=UnitOfTemperature.CELSIUS,
        device_class=SensorDeviceClass.TEMPERATURE,
        state_class=SensorStateClass.MEASUREMENT,
        icon="mdi:pot",
        attrs_fn=lambda d: {
            "pot_min_temp_7d_c": d.get("container_pot_min_temp_7d_c"),
            "pot_min_temp_15d_c": d.get("container_pot_min_temp_15d_c"),
            "pot_freeze_onset": d.get("container_pot_freeze_onset"),
        },
    ),
    MosSensorSpec(
        key="container_pot_freeze_risk_pct",
        device_group=MOS_DEVICE_HAZARDS,
        section="hazards",
        value_key="container_pot_freeze_risk_pct",
        native_unit_of_measurement=PERCENTAGE,
        state_class=SensorStateClass.MEASUREMENT,
        icon="mdi:snowflake-check",
        attrs_fn=lambda d: {
            "pot_freeze_onset": d.get("container_pot_freeze_onset"),
            "pot_min_temp_7d_c": d.get("container_pot_min_temp_7d_c"),
        },
    ),
    MosSensorSpec(
        key="winter_desiccation_risk_pct",
        device_group=MOS_DEVICE_HAZARDS,
        section="hazards",
        value_key="winter_desiccation_risk_pct",
        native_unit_of_measurement=PERCENTAGE,
        state_class=SensorStateClass.MEASUREMENT,
        icon="mdi:pine-tree-fire",
        attrs_fn=lambda d: {
            "exposure_hours_7d": d.get("winter_desiccation_hours_7d"),
            "onset": d.get("winter_desiccation_onset"),
        },
    ),
    MosSensorSpec(
        key="wind_hazard_risk_pct",
        device_group=MOS_DEVICE_HAZARDS,
        section="hazards",
        value_key="wind_hazard_risk_pct",
        native_unit_of_measurement=PERCENTAGE,
        state_class=SensorStateClass.MEASUREMENT,
        icon="mdi:weather-windy-variant",
        attrs_fn=lambda d: {
            "onset": d.get("wind_hazard_onset"),
            "max_wind_speed_72h_ms": d.get("max_wind_speed_72h_ms"),
            "max_wind_gust_72h_ms": d.get("max_wind_gust_72h_ms"),
        },
    ),
    MosSensorSpec(
        key="max_wind_gust_72h_ms",
        device_group=MOS_DEVICE_HAZARDS,
        section="hazards",
        value_key="max_wind_gust_72h_ms",
        native_unit_of_measurement=UnitOfSpeed.METERS_PER_SECOND,
        device_class=SensorDeviceClass.WIND_SPEED,
        state_class=SensorStateClass.MEASUREMENT,
        icon="mdi:windsock",
    ),
    MosSensorSpec(
        key="sukhovey_heat_risk_pct",
        device_group=MOS_DEVICE_HAZARDS,
        section="hazards",
        value_key="sukhovey_heat_risk_pct",
        native_unit_of_measurement=PERCENTAGE,
        state_class=SensorStateClass.MEASUREMENT,
        icon="mdi:weather-sunny-alert",
        attrs_fn=lambda d: {"max_temp_7d_c": d.get("orchard_max_temp_7d_c")},
    ),
    MosSensorSpec(
        key="max_vpd_72h_kpa",
        device_group=MOS_DEVICE_HAZARDS,
        section="hazards",
        value_key="max_vpd_72h_kpa",
        native_unit_of_measurement=UnitOfPressure.KPA,
        device_class=SensorDeviceClass.PRESSURE,
        state_class=SensorStateClass.MEASUREMENT,
        icon="mdi:water-percent-alert",
    ),
    MosSensorSpec(
        key="freezing_rain_glaze_risk_pct",
        device_group=MOS_DEVICE_HAZARDS,
        section="hazards",
        value_key="freezing_rain_glaze_risk_pct",
        native_unit_of_measurement=PERCENTAGE,
        state_class=SensorStateClass.MEASUREMENT,
        icon="mdi:weather-snowy-rainy",
        attrs_fn=lambda d: {"onset": d.get("freezing_rain_onset")},
    ),
    MosSensorSpec(
        key="rain_sum_72h_mm",
        device_group=MOS_DEVICE_HAZARDS,
        section="hazards",
        value_key="rain_sum_72h_mm",
        native_unit_of_measurement=UnitOfPrecipitationDepth.MILLIMETERS,
        device_class=SensorDeviceClass.PRECIPITATION,
        state_class=SensorStateClass.MEASUREMENT,
        icon="mdi:weather-pouring",
        attrs_fn=lambda d: {"max_24h_rain_72h_mm": d.get("max_24h_rain_72h_mm")},
    ),
    MosSensorSpec(
        key="spray_window_hours_72h",
        device_group=MOS_DEVICE_HAZARDS,
        section="hazards",
        value_key="spray_window_hours_72h",
        native_unit_of_measurement=UnitOfTime.HOURS,
        state_class=SensorStateClass.MEASUREMENT,
        icon="mdi:sprinkler-variant",
        attrs_fn=lambda d: {"next_spray_window_start": d.get("next_spray_window_start")},
    ),
    MosSensorSpec(
        key="convective_storm_risk_90m_pct",
        device_group=MOS_DEVICE_HAZARDS,
        section="hazards",
        value_key="convective_storm_risk_90m_pct",
        native_unit_of_measurement=PERCENTAGE,
        state_class=SensorStateClass.MEASUREMENT,
        icon="mdi:weather-lightning-rainy",
        attrs_fn=lambda d: {
            "blitzortung_connected": d.get("blitzortung_connected"),
            "lightning_strikes_30m_50km": d.get("lightning_strikes_30m_50km"),
            "lightning_approaching": d.get("lightning_approaching"),
            "radar_coverage_active": d.get("radar_coverage_active"),
            "radar_max_dbz_30km": d.get("radar_max_dbz_30km"),
            "nowcast_max_gust_90m_ms": d.get("nowcast_max_gust_90m_ms"),
            "nowcast_cape_jkg": d.get("nowcast_cape_jkg"),
        },
    ),
    MosSensorSpec(
        key="lightning_nearest_distance_km",
        device_group=MOS_DEVICE_HAZARDS,
        section="hazards",
        value_key="lightning_nearest_distance_km",
        native_unit_of_measurement=UnitOfLength.KILOMETERS,
        device_class=SensorDeviceClass.DISTANCE,
        state_class=SensorStateClass.MEASUREMENT,
        icon="mdi:flash-alert",
        attrs_fn=lambda d: {
            "blitzortung_connected": d.get("blitzortung_connected"),
            "bearing_deg": d.get("lightning_nearest_bearing_deg"),
            "compass_sector": d.get("lightning_nearest_sector"),
            "strikes_30m_50km": d.get("lightning_strikes_30m_50km"),
            "strikes_15m_25km": d.get("lightning_strikes_15m_25km"),
            "approaching": d.get("lightning_approaching"),
            "eta_min": d.get("lightning_eta_min"),
        },
    ),
    MosSensorSpec(
        key="nowcast_rain_90m_mm",
        device_group=MOS_DEVICE_HAZARDS,
        section="hazards",
        value_key="nowcast_rain_90m_mm",
        native_unit_of_measurement=UnitOfPrecipitationDepth.MILLIMETERS,
        device_class=SensorDeviceClass.PRECIPITATION,
        state_class=SensorStateClass.MEASUREMENT,
        icon="mdi:weather-pouring",
        attrs_fn=lambda d: {
            "rain_eta_min": d.get("nowcast_rain_eta_min"),
            "radar_dbz_overhead": d.get("radar_dbz_overhead"),
            "radar_max_dbz_30km": d.get("radar_max_dbz_30km"),
            "radar_upwind_sector": d.get("radar_upwind_sector"),
        },
    ),
    MosSensorSpec(
        key="nowcast_rain_eta_min",
        device_group=MOS_DEVICE_HAZARDS,
        section="hazards",
        value_key="nowcast_rain_eta_min",
        native_unit_of_measurement=UnitOfTime.MINUTES,
        device_class=SensorDeviceClass.DURATION,
        state_class=SensorStateClass.MEASUREMENT,
        icon="mdi:timer-alert-outline",
    ),
)


MOS_SEASONAL_SENSORS: tuple[MosSensorSpec, ...] = (
    MosSensorSpec(
        key="seasonal_3m_rain_p50_mm",
        device_group=MOS_DEVICE_SEASONAL,
        section="seasonal",
        value_key="seasonal_3m_rain_p50_mm",
        native_unit_of_measurement=UnitOfPrecipitationDepth.MILLIMETERS,
        device_class=SensorDeviceClass.PRECIPITATION,
        state_class=SensorStateClass.MEASUREMENT,
        icon="mdi:weather-rainy",
        attrs_fn=lambda d: {
            "window_3m": d.get("window_3m"),
            "ensemble_members": d.get("ensemble_members"),
            "rain_p10_dry_mm": d.get("seasonal_3m_rain_p10_mm"),
            "rain_p90_wet_mm": d.get("seasonal_3m_rain_p90_mm"),
            "norm_30yr_rain_mm": d.get("seasonal_3m_norm_rain_mm"),
        },
    ),
    MosSensorSpec(
        key="seasonal_3m_rain_p10_mm",
        device_group=MOS_DEVICE_SEASONAL,
        section="seasonal",
        value_key="seasonal_3m_rain_p10_mm",
        native_unit_of_measurement=UnitOfPrecipitationDepth.MILLIMETERS,
        device_class=SensorDeviceClass.PRECIPITATION,
        state_class=SensorStateClass.MEASUREMENT,
        icon="mdi:water-alert-outline",
        attrs_fn=lambda d: {
            "window_3m": d.get("window_3m"),
            "norm_30yr_rain_mm": d.get("seasonal_3m_norm_rain_mm"),
        },
    ),
    MosSensorSpec(
        key="seasonal_6m_rain_p50_mm",
        device_group=MOS_DEVICE_SEASONAL,
        section="seasonal",
        value_key="seasonal_6m_rain_p50_mm",
        native_unit_of_measurement=UnitOfPrecipitationDepth.MILLIMETERS,
        device_class=SensorDeviceClass.PRECIPITATION,
        state_class=SensorStateClass.MEASUREMENT,
        icon="mdi:calendar-month-outline",
        attrs_fn=lambda d: {
            "window_6m": d.get("window_6m"),
            "rain_p10_dry_mm": d.get("seasonal_6m_rain_p10_mm"),
            "rain_p90_wet_mm": d.get("seasonal_6m_rain_p90_mm"),
            "norm_30yr_rain_mm": d.get("seasonal_6m_norm_rain_mm"),
            "drought_prob_6m_pct": d.get("seasonal_6m_drought_prob_pct"),
            "wet_prob_6m_pct": d.get("seasonal_6m_wet_prob_pct"),
            "monthly_breakdown": d.get("monthly_breakdown"),
        },
    ),
    MosSensorSpec(
        key="seasonal_3m_drought_prob_pct",
        device_group=MOS_DEVICE_SEASONAL,
        section="seasonal",
        value_key="seasonal_3m_drought_prob_pct",
        native_unit_of_measurement=PERCENTAGE,
        state_class=SensorStateClass.MEASUREMENT,
        icon="mdi:water-off-outline",
        attrs_fn=lambda d: {"window_3m": d.get("window_3m")},
    ),
    MosSensorSpec(
        key="seasonal_3m_wet_prob_pct",
        device_group=MOS_DEVICE_SEASONAL,
        section="seasonal",
        value_key="seasonal_3m_wet_prob_pct",
        native_unit_of_measurement=PERCENTAGE,
        state_class=SensorStateClass.MEASUREMENT,
        icon="mdi:weather-pouring",
        attrs_fn=lambda d: {"window_3m": d.get("window_3m")},
    ),
    MosSensorSpec(
        key="seasonal_3m_et0_mm",
        device_group=MOS_DEVICE_SEASONAL,
        section="seasonal",
        value_key="seasonal_3m_et0_mm",
        native_unit_of_measurement=UnitOfPrecipitationDepth.MILLIMETERS,
        device_class=SensorDeviceClass.PRECIPITATION,
        state_class=SensorStateClass.MEASUREMENT,
        icon="mdi:waves-arrow-up",
        attrs_fn=lambda d: {
            "window_3m": d.get("window_3m"),
            "seasonal_6m_et0_mm": d.get("seasonal_6m_et0_mm"),
        },
    ),
    MosSensorSpec(
        key="seasonal_3m_water_balance_mm",
        device_group=MOS_DEVICE_SEASONAL,
        section="seasonal",
        value_key="seasonal_3m_water_balance_mm",
        native_unit_of_measurement=UnitOfPrecipitationDepth.MILLIMETERS,
        state_class=SensorStateClass.MEASUREMENT,
        icon="mdi:scale-unbalanced",
        attrs_fn=lambda d: {
            "window_3m": d.get("window_3m"),
            "water_balance_p10_dry_mm": d.get("seasonal_3m_water_balance_p10_mm"),
            "norm_30yr_balance_mm": d.get("seasonal_3m_norm_balance_mm"),
        },
    ),
    MosSensorSpec(
        key="seasonal_6m_water_balance_mm",
        device_group=MOS_DEVICE_SEASONAL,
        section="seasonal",
        value_key="seasonal_6m_water_balance_mm",
        native_unit_of_measurement=UnitOfPrecipitationDepth.MILLIMETERS,
        state_class=SensorStateClass.MEASUREMENT,
        icon="mdi:water-sync",
        attrs_fn=lambda d: {
            "window_6m": d.get("window_6m"),
            "water_balance_p10_dry_mm": d.get("seasonal_6m_water_balance_p10_mm"),
            "norm_30yr_balance_mm": d.get("seasonal_6m_norm_balance_mm"),
        },
    ),
    MosSensorSpec(
        key="seasonal_3m_temp_anom_c",
        device_group=MOS_DEVICE_SEASONAL,
        section="seasonal",
        value_key="seasonal_3m_temp_anom_c",
        native_unit_of_measurement=UnitOfTemperature.CELSIUS,
        device_class=SensorDeviceClass.TEMPERATURE_DELTA,
        state_class=SensorStateClass.MEASUREMENT,
        icon="mdi:thermometer-lines",
        attrs_fn=lambda d: {
            "window_3m": d.get("window_3m"),
            "warmer_tercile_prob_pct": d.get("seasonal_3m_warmer_prob_pct"),
        },
    ),
)


MOS_BINARY_SENSORS: tuple[MosBinarySensorSpec, ...] = (
    MosBinarySensorSpec(
        key="model_drift_alert",
        device_group=MOS_DEVICE_VERIFICATION,
        section="verification",
        value_key="model_drift_alert",
        device_class=BinarySensorDeviceClass.PROBLEM,
        icon="mdi:alert-decagram-outline",
        attrs_fn=lambda d: {
            "bias_temp_24h_7d_c": d.get("bias_temp_24h_7d_c"),
            "skill_vs_raw_nwp_pct": d.get("skill_vs_raw_nwp_pct"),
            "model_last_trained_utc": d.get("model_last_trained_utc"),
        },
    ),
    MosBinarySensorSpec(
        key="frost_alert_72h",
        device_group=MOS_DEVICE_HAZARDS,
        section="hazards",
        value_key="frost_alert_72h",
        device_class=BinarySensorDeviceClass.COLD,
        icon="mdi:snowflake-alert",
        attrs_fn=lambda d: {
            "frost_prob_72h_pct": d.get("frost_prob_72h_pct"),
            "min_temp_72h_c": d.get("orchard_min_temp_72h_c"),
            "frost_onset_72h": d.get("frost_onset_72h"),
        },
    ),
    MosBinarySensorSpec(
        key="container_pot_freeze_alert",
        device_group=MOS_DEVICE_HAZARDS,
        section="hazards",
        value_key="container_pot_freeze_alert",
        device_class=BinarySensorDeviceClass.COLD,
        icon="mdi:pot-mix-outline",
        attrs_fn=lambda d: {
            "pot_min_temp_72h_c": d.get("container_pot_min_temp_72h_c"),
            "pot_min_temp_7d_c": d.get("container_pot_min_temp_7d_c"),
            "pot_freeze_onset": d.get("container_pot_freeze_onset"),
        },
    ),
    MosBinarySensorSpec(
        key="winter_desiccation_alert",
        device_group=MOS_DEVICE_HAZARDS,
        section="hazards",
        value_key="winter_desiccation_alert",
        device_class=BinarySensorDeviceClass.PROBLEM,
        icon="mdi:pine-tree-fire",
        attrs_fn=lambda d: {
            "winter_desiccation_risk_pct": d.get("winter_desiccation_risk_pct"),
            "exposure_hours_7d": d.get("winter_desiccation_hours_7d"),
            "onset": d.get("winter_desiccation_onset"),
        },
    ),
    MosBinarySensorSpec(
        key="strong_wind_alert",
        device_group=MOS_DEVICE_HAZARDS,
        section="hazards",
        value_key="strong_wind_alert",
        device_class=BinarySensorDeviceClass.SAFETY,
        icon="mdi:weather-hurricane-outline",
        attrs_fn=lambda d: {
            "max_wind_speed_72h_ms": d.get("max_wind_speed_72h_ms"),
            "max_wind_gust_72h_ms": d.get("max_wind_gust_72h_ms"),
            "onset": d.get("wind_hazard_onset"),
        },
    ),
    MosBinarySensorSpec(
        key="sukhovey_heat_alert",
        device_group=MOS_DEVICE_HAZARDS,
        section="hazards",
        value_key="sukhovey_heat_alert",
        device_class=BinarySensorDeviceClass.HEAT,
        icon="mdi:weather-sunny-alert",
        attrs_fn=lambda d: {
            "sukhovey_heat_risk_pct": d.get("sukhovey_heat_risk_pct"),
            "max_vpd_72h_kpa": d.get("max_vpd_72h_kpa"),
        },
    ),
    MosBinarySensorSpec(
        key="freezing_rain_glaze_alert",
        device_group=MOS_DEVICE_HAZARDS,
        section="hazards",
        value_key="freezing_rain_glaze_alert",
        device_class=BinarySensorDeviceClass.SAFETY,
        icon="mdi:weather-snowy-rainy",
        attrs_fn=lambda d: {
            "freezing_rain_glaze_risk_pct": d.get("freezing_rain_glaze_risk_pct"),
            "onset": d.get("freezing_rain_onset"),
        },
    ),
    MosBinarySensorSpec(
        key="heavy_rain_alert",
        device_group=MOS_DEVICE_HAZARDS,
        section="hazards",
        value_key="heavy_rain_alert",
        device_class=BinarySensorDeviceClass.MOISTURE,
        icon="mdi:weather-pouring",
        attrs_fn=lambda d: {
            "rain_sum_72h_mm": d.get("rain_sum_72h_mm"),
            "max_24h_rain_72h_mm": d.get("max_24h_rain_72h_mm"),
        },
    ),
    MosBinarySensorSpec(
        key="storm_squall_nowcast_alert",
        device_group=MOS_DEVICE_HAZARDS,
        section="hazards",
        value_key="storm_squall_nowcast_alert",
        device_class=BinarySensorDeviceClass.SAFETY,
        icon="mdi:weather-lightning",
        attrs_fn=lambda d: {
            "convective_storm_risk_90m_pct": d.get("convective_storm_risk_90m_pct"),
            "lightning_nearest_distance_km": d.get("lightning_nearest_distance_km"),
            "lightning_sector": d.get("lightning_nearest_sector"),
            "nowcast_rain_90m_mm": d.get("nowcast_rain_90m_mm"),
            "nowcast_rain_eta_min": d.get("nowcast_rain_eta_min"),
        },
    ),
    MosBinarySensorSpec(
        key="seasonal_drought_alert",
        device_group=MOS_DEVICE_SEASONAL,
        section="seasonal",
        value_key="seasonal_drought_alert",
        device_class=BinarySensorDeviceClass.PROBLEM,
        icon="mdi:water-alert",
        attrs_fn=lambda d: {
            "window_3m": d.get("window_3m"),
            "drought_prob_3m_pct": d.get("seasonal_3m_drought_prob_pct"),
            "water_balance_3m_mm": d.get("seasonal_3m_water_balance_mm"),
            "norm_30yr_balance_3m_mm": d.get("seasonal_3m_norm_balance_mm"),
        },
    ),
)
