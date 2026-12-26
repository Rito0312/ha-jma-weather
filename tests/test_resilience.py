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

from custom_components.jma_weather.api import JmaApi, JmaError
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


@pytest.mark.freeze_time(NOW)
async def test_open_meteo_times_are_jst(hass: HomeAssistant, setup_home, api):
    """HA のタイムゾーンが日本でなくても、日本時間で要求した Open-Meteo の時刻は日本時間で読む."""
    await hass.config.async_update(time_zone="UTC")
    api.observations.side_effect = JmaError("down")
    e = entry()
    await _setup(hass, e)
    om = e.runtime_data.data.open_meteo
    assert om.current.time.utcoffset() == timedelta(hours=9)
    assert all(h.time.utcoffset() == timedelta(hours=9) for h in om.hours)


async def test_interval_is_kept_when_fetching_takes_time(hass: HomeAssistant, setup_home, api, freezer):
    """取得に数秒かかっても、30分ごとの取得が35分ごとにずれない."""
    freezer.move_to(NOW)
    raw = api.forecast.return_value

    async def slow(_office):
        freezer.tick(timedelta(seconds=3))
        return raw

    api.forecast.side_effect = slow
    await _setup(hass, entry())
    assert api.forecast.await_count == 1
    start = dt_util.parse_datetime(NOW)
    for i in range(1, 7):  # 5分ごとの更新を6回（30分後まで）
        freezer.move_to(start + timedelta(minutes=5 * i, seconds=1))
        await hass.config_entries.async_entries(DOMAIN)[0].runtime_data.async_refresh()
    assert api.forecast.await_count == 2


async def test_warnings_stay_when_weather_is_all_down(hass: HomeAssistant, setup_home, api, freezer):
    """天気の元データが全部取れなくても、警報が取れていれば警報のセンサーは使える."""
    freezer.move_to(NOW)
    await _setup(hass, entry(warning_area=SAPPORO_CITY))
    weather = _entity_id(hass)
    for source in (api.observations, api.forecast, api.open_meteo):
        source.side_effect = JmaError("down")
    for _ in range(12 * 12 + 2):  # 12時間は前回の予報を使うので、それより後
        freezer.tick(timedelta(minutes=5))
        await hass.config_entries.async_entries(DOMAIN)[0].runtime_data.async_refresh()
    await hass.async_block_till_done()
    assert hass.states.get(weather).state == "unavailable"
    assert _sensor(hass, "warnings").state == "着雪注意報"
    assert _sensor(hass, "warning_level").state == "2"


@pytest.mark.freeze_time(NOW)
async def test_setup_with_only_warnings(hass: HomeAssistant, setup_home, api):
    """起動時に天気の元データが全部取れなくても、警報のセンサーは作る."""
    for source in (api.observations, api.forecast, api.open_meteo):
        source.side_effect = JmaError("down")
    e = entry(warning_area=SAPPORO_CITY)
    await _setup(hass, e)
    assert e.state is ConfigEntryState.LOADED
    assert _sensor(hass, "warnings").state == "着雪注意報"
    assert hass.states.get(_entity_id(hass)).state == "unavailable"


async def test_slow_grid_does_not_hold_back_warnings(hass: HomeAssistant, setup_home, api):
    """天気分布予報（約40ファイル）が遅いときは途中でやめ、警報・天気を待たせない."""
    async def stuck(*_args):
        await asyncio.Event().wait()

    api.grid_layer.side_effect = stuck
    with patch("custom_components.jma_weather.coordinator.GRID_TIMEOUT", 0.05, create=True):
        async with asyncio.timeout(5):
            await _setup(hass, entry(warning_area=SAPPORO_CITY))
    assert _sensor(hass, "warnings").state == "着雪注意報"
    assert _problems(hass, "天気分布予報")


async def test_repair_issue_when_warnings_stop(hass: HomeAssistant, setup_home, api, freezer):
    """警報が30分より長く取れなければ「修理」に出し、回復したら消す."""
    freezer.move_to(NOW)
    e = entry(warning_area=SAPPORO_CITY)
    await _setup(hass, e)
    assert _issues(hass) == []
    api.warnings.side_effect = JmaError("down")
    for _ in range(6):
        await _tick(hass, freezer)
    assert _issues(hass) == []  # 30分までは前回の値
    await _tick(hass, freezer)
    assert _issues(hass) == ["warnings_unavailable"]
    api.warnings.side_effect = None
    await _tick(hass, freezer)
    assert _issues(hass) == []
    # 出たまま統合を外しても残らない
    api.warnings.side_effect = JmaError("down")
    for _ in range(7):
        await _tick(hass, freezer)
    assert _issues(hass)
    await hass.config_entries.async_unload(e.entry_id)
    assert _issues(hass) == []


async def test_home_position_is_rounded_for_open_meteo():
    """外部（Open-Meteo）に送る自宅の座標は、小数3桁（約100m）に丸める."""
    sent = {}
    client = JmaApi(None)

    async def fake(url, params=None, text=False):
        sent.update(params)
        return {}

    with patch.object(client, "_get", fake):
        await client.open_meteo(43.061234, 141.329876)
    assert (sent["latitude"], sent["longitude"]) == ("43.061", "141.330")
