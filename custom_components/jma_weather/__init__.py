"""気象庁の天気予報とアメダスの観測値で天気エンティティを作る."""
from __future__ import annotations

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .api import JmaApi
from .const import DOMAIN, ISSUE_WARNINGS
from .coordinator import JmaCoordinator

PLATFORMS = [Platform.WEATHER, Platform.SENSOR]


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    coordinator = JmaCoordinator(hass, entry, JmaApi(async_get_clientsession(hass)))
    await coordinator.async_config_entry_first_refresh()
    entry.runtime_data = coordinator
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    entry.async_on_unload(entry.add_update_listener(_reload))
    return True


async def _reload(hass: HomeAssistant, entry: ConfigEntry) -> None:
    await hass.config_entries.async_reload(entry.entry_id)


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    # 統合を外した・無効にした後に残さない（読み込み直しなら、まだ取れなければ30分後にまた出る）
    ir.async_delete_issue(hass, DOMAIN, f"{ISSUE_WARNINGS}_{entry.entry_id}")
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
