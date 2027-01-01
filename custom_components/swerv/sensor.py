"""Sensor platform for SWERV Air."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
    SensorStateClass,
)
from homeassistant.const import (
    PERCENTAGE,
    EntityCategory,
    UnitOfTemperature,
)

try:
    from homeassistant.const import UnitOfRatio

    _PPM_UNIT = UnitOfRatio.PARTS_PER_MILLION
except ImportError:
    from homeassistant.const import CONCENTRATION_PARTS_PER_MILLION

    _PPM_UNIT = CONCENTRATION_PARTS_PER_MILLION
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.typing import StateType

from .api import SwervDeviceState
from .coordinator import SwervDataUpdateCoordinator
from .entity import SwervEntity

if TYPE_CHECKING:
    from . import SwervConfigEntry


@dataclass(frozen=True, kw_only=True)
class SwervSensorEntityDescription(SensorEntityDescription):
    """Describes a SWERV Air sensor entity."""

    value_fn: Callable[[SwervDeviceState], StateType]


SENSOR_DESCRIPTIONS: tuple[SwervSensorEntityDescription, ...] = (
    SwervSensorEntityDescription(
        key="co2",
        translation_key="co2",
        device_class=SensorDeviceClass.CO2,
        native_unit_of_measurement=_PPM_UNIT,
        state_class=SensorStateClass.MEASUREMENT,
        value_fn=lambda state: state.get_int("indoor_co2"),
    ),
    SwervSensorEntityDescription(
        key="co2_instantaneous",
        translation_key="co2_instantaneous",
        device_class=SensorDeviceClass.CO2,
        native_unit_of_measurement=_PPM_UNIT,
        state_class=SensorStateClass.MEASUREMENT,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
        value_fn=lambda state: state.get_int("indoor_co2_inst"),
    ),
    SwervSensorEntityDescription(
        key="humidity",
        translation_key="humidity",
        device_class=SensorDeviceClass.HUMIDITY,
        native_unit_of_measurement=PERCENTAGE,
        state_class=SensorStateClass.MEASUREMENT,
        value_fn=lambda state: state.get_int("indoor_rh"),
    ),
    SwervSensorEntityDescription(
        key="temperature",
        translation_key="temperature",
        device_class=SensorDeviceClass.TEMPERATURE,
        native_unit_of_measurement=UnitOfTemperature.CELSIUS,
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=1,
        value_fn=lambda state: state.get_float("indoor_temp"),
    ),
    SwervSensorEntityDescription(
        key="fan_speed",
        translation_key="fan_speed",
        native_unit_of_measurement=PERCENTAGE,
        state_class=SensorStateClass.MEASUREMENT,
        icon="mdi:fan",
        value_fn=lambda state: state.live_speed,
    ),
    SwervSensorEntityDescription(
        key="speed_ceiling",
        translation_key="speed_ceiling",
        native_unit_of_measurement=PERCENTAGE,
        state_class=SensorStateClass.MEASUREMENT,
        entity_category=EntityCategory.DIAGNOSTIC,
        icon="mdi:fan-chevron-up",
        value_fn=lambda state: state.speed_ceiling,
    ),
    SwervSensorEntityDescription(
        key="rpm1",
        translation_key="rpm1",
        native_unit_of_measurement="rpm",
        state_class=SensorStateClass.MEASUREMENT,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
        icon="mdi:fan",
        value_fn=lambda state: state.get_int("rpm1"),
    ),
    SwervSensorEntityDescription(
        key="rpm3",
        translation_key="rpm3",
        native_unit_of_measurement="rpm",
        state_class=SensorStateClass.MEASUREMENT,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
        icon="mdi:fan",
        value_fn=lambda state: state.get_int("rpm3"),
    ),
    SwervSensorEntityDescription(
        key="airflow_direction",
        translation_key="airflow_direction",
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
        icon="mdi:swap-horizontal",
        value_fn=lambda state: state.get_str("dir"),
    ),
    SwervSensorEntityDescription(
        key="thermistor_1",
        translation_key="thermistor_1",
        device_class=SensorDeviceClass.TEMPERATURE,
        native_unit_of_measurement=UnitOfTemperature.CELSIUS,
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=1,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
        value_fn=lambda state: state.get_float("thermistor_1"),
    ),
    SwervSensorEntityDescription(
        key="thermistor_2",
        translation_key="thermistor_2",
        device_class=SensorDeviceClass.TEMPERATURE,
        native_unit_of_measurement=UnitOfTemperature.CELSIUS,
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=1,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
        value_fn=lambda state: state.get_float("thermistor_2"),
    ),
    SwervSensorEntityDescription(
        key="thermistor_3",
        translation_key="thermistor_3",
        device_class=SensorDeviceClass.TEMPERATURE,
        native_unit_of_measurement=UnitOfTemperature.CELSIUS,
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=1,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
        value_fn=lambda state: state.get_float("thermistor_3"),
    ),
    SwervSensorEntityDescription(
        key="thermistor_4",
        translation_key="thermistor_4",
        device_class=SensorDeviceClass.TEMPERATURE,
        native_unit_of_measurement=UnitOfTemperature.CELSIUS,
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=1,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
        value_fn=lambda state: state.get_float("thermistor_4"),
    ),
    SwervSensorEntityDescription(
        key="co2_peak",
        translation_key="co2_peak",
        device_class=SensorDeviceClass.CO2,
        native_unit_of_measurement=_PPM_UNIT,
        state_class=SensorStateClass.MEASUREMENT,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
        value_fn=lambda state: state.get_int("co2_peak"),
    ),
    SwervSensorEntityDescription(
        key="co2_frc",
        translation_key="co2_frc",
        native_unit_of_measurement=_PPM_UNIT,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
        value_fn=lambda state: state.get_int("co2_frc"),
    ),
    SwervSensorEntityDescription(
        key="humidity_instantaneous",
        translation_key="humidity_instantaneous",
        device_class=SensorDeviceClass.HUMIDITY,
        native_unit_of_measurement=PERCENTAGE,
        state_class=SensorStateClass.MEASUREMENT,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
        value_fn=lambda state: state.get_int("indoor_rh_inst"),
    ),
    SwervSensorEntityDescription(
        key="ui_firmware",
        translation_key="ui_firmware",
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
        value_fn=lambda state: state.ui_firmware_version,
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: SwervConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up SWERV Air sensor entities from a config entry."""
    coordinator = entry.runtime_data
    known_devices: set[str] = set()

    @callback
    def _async_add_new_devices() -> None:
        new_entities: list[SwervSensor] = []
        for device_id in coordinator.data or {}:
            if device_id not in known_devices:
                known_devices.add(device_id)
                new_entities.extend(
                    SwervSensor(coordinator, device_id, description)
                    for description in SENSOR_DESCRIPTIONS
                )
        if new_entities:
            async_add_entities(new_entities)

    _async_add_new_devices()
    entry.async_on_unload(coordinator.async_add_listener(_async_add_new_devices))


class SwervSensor(SwervEntity, SensorEntity):
    """Representation of a SWERV Air telemetry sensor."""

    entity_description: SwervSensorEntityDescription

    def __init__(
        self,
        coordinator: SwervDataUpdateCoordinator,
        golioth_device_id: str,
        description: SwervSensorEntityDescription,
    ) -> None:
        super().__init__(coordinator, golioth_device_id)
        self.entity_description = description
        self._attr_unique_id = f"{golioth_device_id}_{description.key}"

    @property
    def native_value(self) -> StateType:
        """Return the current sensor reading."""
        state = self.device_state
        if state is None:
            return None
        return self.entity_description.value_fn(state)
