"""Base entity for WLED Sunrise."""

from homeassistant.helpers.entity import EntityDescription
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .coordinator import SunriseCoordinator


class SunriseEntity(CoordinatorEntity[SunriseCoordinator]):
    """An entity on the light's sunrise device."""

    _attr_has_entity_name = True

    def __init__(
        self, coordinator: SunriseCoordinator, description: EntityDescription
    ) -> None:
        """Attach the entity to the sunrise device."""
        super().__init__(coordinator)
        self.entity_description = description
        self._attr_unique_id = f"{coordinator.mac}_{description.key}"
        self._attr_device_info = coordinator.device_info
