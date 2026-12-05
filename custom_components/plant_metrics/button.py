"""Button platform for Plant & Orchard Metrics."""

from __future__ import annotations

from homeassistant.components.button import ButtonEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import (
    CONF_ENTRY_TYPE,
    DOMAIN,
    ENTRY_TYPE_MOS_SERVER,
    ENTRY_TYPE_PLANT_BLOCK,
    MOS_DEVICE_VERIFICATION,
)
from .coordinator import PlantBlockCoordinator
from .entity import PlantMetricsBlockEntity
from .mos_client import MosServerCoordinator, PlantMetricsMosEntity


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up Plant & Orchard Metrics button entities."""
    entry_type = entry.data.get(CONF_ENTRY_TYPE)
    if entry_type == ENTRY_TYPE_MOS_SERVER:
        mos_coord: MosServerCoordinator = hass.data[DOMAIN][entry.entry_id]
        async_add_entities(
            [
                PlantMetricsRefreshMosForecastsButton(mos_coord),
                PlantMetricsRetrainMosModelsButton(mos_coord),
            ]
        )
        return
    if entry_type != ENTRY_TYPE_PLANT_BLOCK:
        return
    coordinator: PlantBlockCoordinator = hass.data[DOMAIN][entry.entry_id]
    async_add_entities(
        [
            PlantMetricsLogRecommendedIrrigationButton(coordinator),
            PlantMetricsResetWaterBalanceButton(coordinator),
            PlantMetricsResetSeasonalAccumulatorsButton(coordinator),
        ]
    )


class PlantMetricsRefreshMosForecastsButton(PlantMetricsMosEntity, ButtonEntity):
    """Trigger immediate NWP + Super-Ensemble forecast refresh on the MOS server."""

    _attr_icon = "mdi:cloud-refresh"

    def __init__(self, coordinator: MosServerCoordinator) -> None:
        super().__init__(coordinator, MOS_DEVICE_VERIFICATION, "refresh_forecasts")

    async def async_press(self) -> None:
        await self.coordinator.async_trigger_refresh()


class PlantMetricsRetrainMosModelsButton(PlantMetricsMosEntity, ButtonEntity):
    """Trigger full LightGBM Quantile MOS model retraining on the MOS server."""

    _attr_icon = "mdi:brain"

    def __init__(self, coordinator: MosServerCoordinator) -> None:
        super().__init__(coordinator, MOS_DEVICE_VERIFICATION, "retrain_mos_models")

    async def async_press(self) -> None:
        await self.coordinator.async_trigger_retrain()


class PlantMetricsLogRecommendedIrrigationButton(
    PlantMetricsBlockEntity, ButtonEntity
):
    """Button to log the currently recommended irrigation dose and reduce deficit."""

    _attr_name = "Log Recommended Irrigation"
    _attr_icon = "mdi:water-plus"

    def __init__(self, coordinator: PlantBlockCoordinator) -> None:
        """Initialize button."""
        super().__init__(coordinator, "log_recommended_irrigation")

    async def async_press(self) -> None:
        """Apply recommended irrigation dose."""
        rec_liters = (
            float(
                self.coordinator.data.get(
                    "recommended_irrigation_liters_per_plant", 0.0
                )
            )
            if self.coordinator.data
            else 0.0
        )
        if rec_liters > 0:
            await self.coordinator.async_log_irrigation(liters_per_tree=rec_liters)
        else:
            await self.coordinator.async_reset_water_balance()


class PlantMetricsResetWaterBalanceButton(PlantMetricsBlockEntity, ButtonEntity):
    """Button to reset root-zone water deficit to 0.0 mm (field capacity)."""

    _attr_name = "Reset Water Deficit (Field Capacity)"
    _attr_icon = "mdi:water-sync"

    def __init__(self, coordinator: PlantBlockCoordinator) -> None:
        """Initialize button."""
        super().__init__(coordinator, "reset_water_deficit")

    async def async_press(self) -> None:
        """Reset water deficit to zero."""
        await self.coordinator.async_reset_water_balance()


class PlantMetricsResetSeasonalAccumulatorsButton(
    PlantMetricsBlockEntity, ButtonEntity
):
    """Button to reset seasonal Chill Hours, Utah Chill Units, and GDD counters."""

    _attr_name = "Reset Seasonal Chill & GDD"
    _attr_icon = "mdi:restart"

    def __init__(self, coordinator: PlantBlockCoordinator) -> None:
        """Initialize button."""
        super().__init__(coordinator, "reset_seasonal_accumulators")

    async def async_press(self) -> None:
        """Reset seasonal accumulators."""
        await self.coordinator.async_reset_seasonal_accumulators()
