"""Test the device identifier migration of the Technische Alternative C.M.I. integration."""
import copy
from unittest.mock import patch

import pytest
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.helpers import area_registry as ar
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from pytest_homeassistant.common import MockConfigEntry

from custom_components.ta_cmi import CMIDataUpdateCoordinator
from custom_components.ta_cmi.const import DOMAIN, NEW_UID

from . import sleep_mock
from .test_sensor import DUMMY_DEVICE_API_DATA, ENTRY_DATA

HOST = "http://192.168.2.101"


@pytest.mark.asyncio
async def test_device_identifier_migrated_from_legacy(hass: HomeAssistant) -> None:
    """Test that a legacy device identifier is migrated in place keeping customizations."""
    with patch(
        "ta_cmi.cmi_api.CMIAPI.get_devices_ids",
        return_value=["2"],
    ), patch(
        "ta_cmi.cmi_api.CMIAPI.get_device_data", return_value=DUMMY_DEVICE_API_DATA
    ), patch("custom_components.ta_cmi.const.DEVICE_DELAY", 1), patch(
        "custom_components.ta_cmi.clock.sleep", wraps=sleep_mock
    ), patch.object(
        CMIDataUpdateCoordinator, "_coe_sleep_function", sleep_mock
    ):
        entry_data = copy.deepcopy(ENTRY_DATA)
        del entry_data[NEW_UID]

        conf_entry: MockConfigEntry = MockConfigEntry(
            domain=DOMAIN, title="NINA", data=entry_data
        )

        conf_entry.add_to_hass(hass)

        device_registry = dr.async_get(hass)
        entity_registry = er.async_get(hass)
        area_registry = ar.async_get(hass)

        area = area_registry.async_create("Garage")

        legacy_device = device_registry.async_get_or_create(
            config_entry_id=conf_entry.entry_id,
            identifiers={(DOMAIN, "2")},
            name="UVR16x2",
            manufacturer="Technische Alternative",
        )
        device_registry.async_update_device(
            legacy_device.id,
            name_by_user="My UVR",
            area_id=area.id,
            labels={"tag1"},
        )
        entity_registry.async_get_or_create(
            "sensor",
            DOMAIN,
            "ta-cmi-2-Input1",
            suggested_object_id="uvr16x2_input_1",
            device_id=legacy_device.id,
        )

        await hass.config_entries.async_setup(conf_entry.entry_id)
        await hass.async_block_till_done()

        assert conf_entry.state == ConfigEntryState.LOADED

        migrated = device_registry.async_get_device_by_identifier(
            (DOMAIN, HOST, "2"), conf_entry.entry_id
        )
        assert migrated is not None
        assert migrated.id == legacy_device.id
        assert migrated.name_by_user == "My UVR"
        assert migrated.area_id == area.id
        assert migrated.labels == {"tag1"}

        assert (
            device_registry.async_get_device_by_identifier(
                (DOMAIN, "2"), conf_entry.entry_id
            )
            is None
        )

        devices = dr.async_entries_for_config_entry(
            device_registry, conf_entry.entry_id
        )
        assert len(devices) == 2

        entity_id = entity_registry.async_get_entity_id(
            "sensor", DOMAIN, "ta-cmi-2-Input1"
        )
        assert entity_id == "sensor.uvr16x2_input_1"
        assert entity_registry.async_get(entity_id).device_id == legacy_device.id


@pytest.mark.asyncio
async def test_duplicate_devices_recovered(hass: HomeAssistant) -> None:
    """Test that a duplicate left by the broken migration is merged and the legacy device removed."""
    with patch(
        "ta_cmi.cmi_api.CMIAPI.get_devices_ids",
        return_value=["2"],
    ), patch(
        "ta_cmi.cmi_api.CMIAPI.get_device_data", return_value=DUMMY_DEVICE_API_DATA
    ), patch("custom_components.ta_cmi.const.DEVICE_DELAY", 1), patch(
        "custom_components.ta_cmi.clock.sleep", wraps=sleep_mock
    ), patch.object(
        CMIDataUpdateCoordinator, "_coe_sleep_function", sleep_mock
    ):
        entry_data = copy.deepcopy(ENTRY_DATA)
        entry_data[NEW_UID] = False

        conf_entry: MockConfigEntry = MockConfigEntry(
            domain=DOMAIN, title="NINA", data=entry_data
        )

        conf_entry.add_to_hass(hass)

        device_registry = dr.async_get(hass)
        entity_registry = er.async_get(hass)
        area_registry = ar.async_get(hass)

        area = area_registry.async_create("Garage")

        legacy_device = device_registry.async_get_or_create(
            config_entry_id=conf_entry.entry_id,
            identifiers={(DOMAIN, "2")},
            name="UVR16x2",
            manufacturer="Technische Alternative",
        )
        device_registry.async_update_device(
            legacy_device.id,
            name_by_user="My UVR",
            area_id=area.id,
            labels={"tag1"},
        )

        duplicate_device = device_registry.async_get_or_create(
            config_entry_id=conf_entry.entry_id,
            identifiers={(DOMAIN, HOST, "2")},
            name="UVR16x2",
            manufacturer="Technische Alternative",
        )

        entity_registry.async_get_or_create(
            "sensor",
            DOMAIN,
            "ta-cmi-2-Input1",
            suggested_object_id="uvr16x2_input_1",
            device_id=duplicate_device.id,
        )

        await hass.config_entries.async_setup(conf_entry.entry_id)
        await hass.async_block_till_done()

        assert conf_entry.state == ConfigEntryState.LOADED

        assert (
            device_registry.async_get_device_by_identifier(
                (DOMAIN, "2"), conf_entry.entry_id
            )
            is None
        )

        surviving = device_registry.async_get_device_by_identifier(
            (DOMAIN, HOST, "2"), conf_entry.entry_id
        )
        assert surviving is not None
        assert surviving.id == duplicate_device.id
        assert surviving.name_by_user == "My UVR"
        assert surviving.area_id == area.id
        assert "tag1" in surviving.labels

        devices = dr.async_entries_for_config_entry(
            device_registry, conf_entry.entry_id
        )
        assert len(devices) == 2

        entity_entry = entity_registry.async_get("sensor.uvr16x2_input_1")
        assert entity_entry is not None
        assert entity_entry.device_id == duplicate_device.id


@pytest.mark.asyncio
async def test_duplicate_with_entities_not_removed(hass: HomeAssistant) -> None:
    """Test that a legacy duplicate with entities is kept and only warned about."""
    with patch(
        "ta_cmi.cmi_api.CMIAPI.get_devices_ids",
        return_value=["2"],
    ), patch(
        "ta_cmi.cmi_api.CMIAPI.get_device_data", return_value=DUMMY_DEVICE_API_DATA
    ), patch("custom_components.ta_cmi.const.DEVICE_DELAY", 1), patch(
        "custom_components.ta_cmi.clock.sleep", wraps=sleep_mock
    ), patch.object(
        CMIDataUpdateCoordinator, "_coe_sleep_function", sleep_mock
    ):
        entry_data = copy.deepcopy(ENTRY_DATA)
        entry_data[NEW_UID] = False

        conf_entry: MockConfigEntry = MockConfigEntry(
            domain=DOMAIN, title="NINA", data=entry_data
        )

        conf_entry.add_to_hass(hass)

        device_registry = dr.async_get(hass)
        entity_registry = er.async_get(hass)

        legacy_device = device_registry.async_get_or_create(
            config_entry_id=conf_entry.entry_id,
            identifiers={(DOMAIN, "2")},
            name="UVR16x2",
            manufacturer="Technische Alternative",
        )
        device_registry.async_update_device(legacy_device.id, name_by_user="My UVR")

        duplicate_device = device_registry.async_get_or_create(
            config_entry_id=conf_entry.entry_id,
            identifiers={(DOMAIN, HOST, "2")},
            name="UVR16x2",
            manufacturer="Technische Alternative",
        )

        entity_registry.async_get_or_create(
            "sensor",
            DOMAIN,
            "ta-cmi-2-Input1",
            suggested_object_id="uvr16x2_input_1",
            device_id=duplicate_device.id,
        )
        entity_registry.async_get_or_create(
            "sensor",
            DOMAIN,
            "ta-cmi-2-Input2",
            suggested_object_id="uvr16x2_node_2_input_2",
            device_id=legacy_device.id,
        )

        await hass.config_entries.async_setup(conf_entry.entry_id)
        await hass.async_block_till_done()

        assert conf_entry.state == ConfigEntryState.LOADED

        assert (
            device_registry.async_get_device_by_identifier(
                (DOMAIN, "2"), conf_entry.entry_id
            )
            is not None
        )
        assert (
            device_registry.async_get_device_by_identifier(
                (DOMAIN, HOST, "2"), conf_entry.entry_id
            )
            is not None
        )

        devices = dr.async_entries_for_config_entry(
            device_registry, conf_entry.entry_id
        )
        assert len(devices) == 3
