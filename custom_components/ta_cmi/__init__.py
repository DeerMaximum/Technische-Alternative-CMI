"""The Technische Alternative C.M.I. integration."""
from __future__ import annotations

import asyncio
import time
from asyncio import timeout
from datetime import timedelta
from types import SimpleNamespace
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import (
    CONF_API_VERSION,
    CONF_HOST,
    CONF_PASSWORD,
    CONF_USERNAME,
    Platform,
)
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from ta_cmi import CMIAPI, ApiError, Device, InvalidCredentialsError, RateLimitError

from .const import (
    CONF_DEVICES,
    CONF_DEVICE_ID,
    CONF_DEVICE_TYPE,
    CONF_SCAN_INTERVAL,
    DEVICE_DELAY,
    DEVICE_TYPE,
    DOMAIN,
    SCAN_INTERVAL,
    _LOGGER,
)
from .device_parser import DeviceParser

PLATFORMS: list[str] = [Platform.SENSOR, Platform.BINARY_SENSOR]

# Private clock so tests can patch sleeps without affecting the shared asyncio module.
clock = SimpleNamespace(sleep=asyncio.sleep)


async def custom_sleep(delay: int) -> None:
    """Custom sleep function to prevent Home Assistant from canceling."""
    start = time.time()
    try:
        await clock.sleep(delay)
    except asyncio.CancelledError:
        elapsed = time.time() - start
        _LOGGER.debug(
            "Sleep cancelled after %s. Sleep remaining time: %s",
            elapsed,
            delay - elapsed,
        )
        await clock.sleep(delay - elapsed)


@callback
def _async_migrate_and_register_devices(
    hass: HomeAssistant, entry: ConfigEntry, coordinator: CMIDataUpdateCoordinator
) -> None:
    """Migrate legacy device identifiers to (DOMAIN, host, device_id) and register devices."""
    device_registry = dr.async_get(hass)
    entity_registry = er.async_get(hass)

    for device_id in coordinator.data:
        host: str = coordinator.data[device_id][CONF_HOST]
        new_identifier = (DOMAIN, host, device_id)

        old_device = device_registry.async_get_device_by_identifier(
            (DOMAIN, device_id), entry.entry_id
        )
        new_device = device_registry.async_get_device_by_identifier(
            new_identifier, entry.entry_id
        )

        if old_device is not None and (new_device is None or new_device.id == old_device.id):
            # Normal migration (upgrade from <= 1.12.1): replace the identifier in
            # place so the existing device keeps its custom name, area and labels.
            _LOGGER.info("Migrating device identifiers for device %s.", device_id)
            device_registry.async_update_device(
                old_device.id, new_identifiers={new_identifier}
            )
        elif old_device is not None and new_device is not None:
            # Duplicate left behind by the broken migration in 1.12.2 - 1.13.3:
            # the new device holds the entities, the old one the customizations.
            if er.async_entries_for_device(
                entity_registry, old_device.id, include_disabled_entities=True
            ):
                _LOGGER.warning(
                    "Not removing duplicate device %s: it still has entities.", old_device.id
                )
            else:
                updates: dict[str, Any] = {}
                if old_device.name_by_user and new_device.name_by_user is None:
                    updates["name_by_user"] = old_device.name_by_user
                if old_device.area_id and new_device.area_id is None:
                    updates["area_id"] = old_device.area_id
                if old_device.labels and not old_device.labels.issubset(new_device.labels):
                    updates["labels"] = old_device.labels | new_device.labels
                if updates:
                    device_registry.async_update_device(new_device.id, **updates)
                device_registry.async_remove_device(old_device.id)

        device_registry.async_get_or_create(
            config_entry_id=entry.entry_id,
            identifiers={new_identifier},
            manufacturer="Technische Alternative",
            name=coordinator.data[device_id][DEVICE_TYPE],
            model=coordinator.data[device_id][DEVICE_TYPE],
            sw_version=str(coordinator.data[device_id][CONF_API_VERSION]),
            configuration_url=host,
        )


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Set up platform from a ConfigEntry."""
    host: str = entry.data.get(CONF_HOST, "")
    username: str = entry.data.get(CONF_USERNAME, "")
    password: str = entry.data.get(CONF_PASSWORD, "")

    devices: dict[str, Any] = entry.data.get(CONF_DEVICES, [])

    update_interval: timedelta = SCAN_INTERVAL

    if entry.data.get(CONF_SCAN_INTERVAL, None) is not None:
        update_interval = timedelta(minutes=entry.data.get(CONF_SCAN_INTERVAL))

    coordinator = CMIDataUpdateCoordinator(
        hass, host, username, password, devices, update_interval
    )

    entry.async_on_unload(entry.add_update_listener(_async_update_listener))

    await coordinator.async_config_entry_first_refresh()

    hass.data.setdefault(DOMAIN, {})[entry.entry_id] = coordinator

    _async_migrate_and_register_devices(hass, entry, coordinator)

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)

    return True


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Unload a config entry."""
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)


async def _async_update_listener(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Handle options update."""
    await hass.config_entries.async_reload(entry.entry_id)


class CMIDataUpdateCoordinator(DataUpdateCoordinator):
    """Class to manage fetching CMI data."""

    _coe_sleep_function = asyncio.sleep

    def __init__(
        self,
        hass: HomeAssistant,
        host: str,
        username: str,
        password: str,
        devices: Any,
        update_interval: timedelta,
    ) -> None:
        """Initialize."""
        self.devices_raw: dict[str, Any] = {}

        self.devices: list[Device] = []
        self.host = host

        cmi_api = CMIAPI(host, username, password, async_get_clientsession(hass))

        for dev_raw in devices:
            device_id: str = dev_raw[CONF_DEVICE_ID]
            device: Device = Device(
                device_id, cmi_api, CMIDataUpdateCoordinator._coe_sleep_function
            )

            if CONF_DEVICE_TYPE in dev_raw:
                device.set_device_type(dev_raw[CONF_DEVICE_TYPE])

            self.devices.append(device)
            self.devices_raw[device_id] = dev_raw

        _LOGGER.debug("Used update interval: %s", update_interval)

        super().__init__(hass, _LOGGER, name=DOMAIN, update_interval=update_interval)

    async def _async_update_data(self) -> dict[str, Any]:
        """Update data."""
        try:
            return_data: dict[str, Any] = {}
            for device in self.devices:
                _LOGGER.debug("Try to update device: %s", device.id)

                async with timeout((DEVICE_DELAY * 2) + 5):
                    await device.update()

                parser: DeviceParser = DeviceParser(device, self.devices_raw[device.id])

                return_data[device.id] = parser.parse()

                return_data[device.id][CONF_HOST] = self.host

                if len(self.devices) != 1:
                    _LOGGER.debug(
                        f"Sleep mode for {DEVICE_DELAY} seconds to prevent rate limiting"
                    )
                    await custom_sleep(DEVICE_DELAY)

            return return_data
        except (InvalidCredentialsError, RateLimitError, ApiError) as err:
            _LOGGER.warning("Update failed with error: %s", str(err))
            _LOGGER.debug(
                "Waiting %s seconds to prevent retrying with an rate limit error",
                DEVICE_DELAY,
            )
            await custom_sleep(DEVICE_DELAY)
            raise UpdateFailed(err) from err
