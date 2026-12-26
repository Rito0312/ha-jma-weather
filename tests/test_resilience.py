"""取得の失敗・遅れがあるときの動作のテスト（HA と組み合わせる）."""
import asyncio
from datetime import timedelta
from unittest.mock import patch

import pytest
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.helpers import issue_registry as ir
from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.common import async_fire_time_changed

from custom_components.jma_weather.api import JmaError
from custom_components.jma_weather.const import DOMAIN

from test_integration import (  # noqa: F401 - api・setup_home は fixture
    NOW,
    _entity_id,
    _sensor,
    _setup,
    api,
    entry,
    grid_layer,
    setup_home,
)

pytestmark = pytest.mark.usefixtures("enable_custom_integrations")

SAPPORO_CITY = "0110000"


async def _tick(hass, freezer, minutes=5):
    freezer.tick(timedelta(minutes=minutes))
    async_fire_time_changed(hass, dt_util.utcnow())
    await hass.async_block_till_done()


def _problems(hass, source):
    problems = hass.states.get(_entity_id(hass)).attributes["problems"]
    return [p for p in problems if p.startswith(source)]


def _issues(hass):
    return [i.translation_key for (domain, _), i in ir.async_get(hass).issues.items() if domain == DOMAIN]


async def test_grid_times_failure_clears(hass: HomeAssistant, setup_home, api, freezer):
    """天気分布予報の時刻の一覧が一度取れなくても、回復すれば（新しい発表が無くても）問題は消える."""
    freezer.move_to(NOW)
    await _setup(hass, entry())
    layers = api.grid_layer.await_count
    api.grid_times.side_effect = JmaError("down")
    for _ in range(3):
        await _tick(hass, freezer)
    assert _problems(hass, "天気分布予報")
    api.grid_times.side_effect = None
    for _ in range(3):
        await _tick(hass, freezer)
    assert _problems(hass, "天気分布予報") == []
    assert api.grid_layer.await_count == layers  # 同じ発表は取り直さない
