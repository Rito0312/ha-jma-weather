"""雷の活動度のセンサーと、気象警報・注意報のセンサー（市区町村を設定したときだけ作る）."""
from __future__ import annotations

from typing import Any

from homeassistant.components.sensor import SensorEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.device_registry import DeviceEntryType, DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import CONF_WARNING_AREA, CONF_WARNING_AREA_NAME, DOMAIN
from .coordinator import JmaCoordinator
from .thunder import THUNDER_NAMES, THUNDER_RADIUS_KM, ThunderState
from .warnings import LEVEL_NAMES, WarningState

# 状態の文字列の上限（HA の状態は255文字まで）
_MAX_STATE = 255

_KEYS = ("warning_level", "warnings")

THUNDER_PAGE = "https://www.jma.go.jp/bosai/nowc/"
WARNING_PAGE = "https://www.jma.go.jp/bosai/warning/"


async def async_setup_entry(
    hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddEntitiesCallback
) -> None:
    coordinator: JmaCoordinator = entry.runtime_data
    async_add_entities([JmaThunderSensor(coordinator, entry)])
    settings = {**entry.data, **entry.options}
    if not settings.get(CONF_WARNING_AREA):
        # 市区町村の設定を外したら、前に作ったセンサーを消す（使用不可のまま残さない）
        registry = er.async_get(hass)
        for key in _KEYS:
            entity_id = registry.async_get_entity_id("sensor", DOMAIN, f"{entry.entry_id}_{key}")
            if entity_id:
                registry.async_remove(entity_id)
        return
    async_add_entities(
        [JmaWarningLevelSensor(coordinator, entry), JmaWarningsSensor(coordinator, entry)]
    )


class _JmaSensor(CoordinatorEntity[JmaCoordinator], SensorEntity):
    _attr_has_entity_name = True

    def __init__(self, coordinator: JmaCoordinator, entry: ConfigEntry, key: str) -> None:
        super().__init__(coordinator)
        self._entry = entry
        self._attr_unique_id = f"{entry.entry_id}_{key}"
        self._attr_translation_key = key
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, entry.entry_id)},
            name=entry.title,
            manufacturer="気象庁",
            entry_type=DeviceEntryType.SERVICE,
            configuration_url="https://www.jma.go.jp/bosai/forecast/",
        )


class JmaThunderSensor(_JmaSensor):
    """自宅の周りの雷の活動度（雷ナウキャストの解析）.

    0=なし, 1=雷可能性あり, 2=雷あり, 3=やや激しい雷, 4=激しい雷。
    """

    _attr_icon = "mdi:weather-lightning"
    _attr_attribution = "気象庁ホームページの雷ナウキャストのデータ（非公式の取得方法）"

    def __init__(self, coordinator: JmaCoordinator, entry: ConfigEntry) -> None:
        super().__init__(coordinator, entry, "thunder_level")

    @property
    def _state(self) -> ThunderState | None:
        data = self.coordinator.data
        return data.thunder if data else None

    @property
    def available(self) -> bool:
        # 新しい解析が取れない状態が続いたら使用不可（「なし」と区別する）
        return super().available and self._state is not None

    @property
    def native_value(self) -> int | None:
        state = self._state
        return state.level if state else None

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        state = self._state
        if state is None:
            return {}
        return {
            "kind": THUNDER_NAMES[state.level],
            "home_level": state.home_level,
            "distance_km": state.distance_km,
            "radius_km": THUNDER_RADIUS_KM,
            "analysis_time": state.time.isoformat(),
            "has_unknown": bool(state.unknown_colors),
            "source_url": THUNDER_PAGE,
        }


class _WarningEntity(_JmaSensor):
    _attr_attribution = "気象庁ホームページの警報・注意報のデータ（非公式の取得方法）"

    @property
    def _state(self) -> WarningState | None:
        data = self.coordinator.data
        return data.warnings if data else None

    @property
    def available(self) -> bool:
        # 取得できない状態が続いたら「不明」にする（古い警報を出し続けない）
        return super().available and self._state is not None


class JmaWarningLevelSensor(_WarningEntity):
    """発表中の警報・注意報の一番高い段階.

    0=なし, 2=注意報, 3=警報, 4=危険警報, 5=特別警報。
    暴風警報など警戒レベルの付かない警報も 3、特別警報は 5。表に無いコードは 3。
    """

    _attr_icon = "mdi:alert"

    def __init__(self, coordinator: JmaCoordinator, entry: ConfigEntry) -> None:
        super().__init__(coordinator, entry, "warning_level")

    @property
    def native_value(self) -> int | None:
        state = self._state
        return state.level if state else None

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        state = self._state
        level = state.level if state else 0
        return {
            "kind": LEVEL_NAMES.get(level, "なし"),
            # 表に無いコードがあれば True（段階は警報として数えている）
            "has_unknown": any(not i.known for i in state.items) if state else False,
        }


class JmaWarningsSensor(_WarningEntity):
    """発表中の警報・注意報の一覧（状態は「レベル３大雨警報、雷注意報」のような文）."""

    _attr_icon = "mdi:alert-outline"

    def __init__(self, coordinator: JmaCoordinator, entry: ConfigEntry) -> None:
        super().__init__(coordinator, entry, "warnings")

    @property
    def native_value(self) -> str | None:
        state = self._state
        if state is None:
            return None
        text = state.summary
        if len(text) > _MAX_STATE:
            text = text[: _MAX_STATE - 1] + "…"
        return text

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        settings = {**self._entry.data, **self._entry.options}
        state = self._state
        items = state.sorted_items() if state else []
        return {
            "area_code": settings.get(CONF_WARNING_AREA),
            "area_name": settings.get(CONF_WARNING_AREA_NAME),
            "level": state.level if state else None,
            # 警報以上（特別警報・危険警報・警報）と注意報
            "warnings": [i.label for i in items if i.level >= 3],
            "advisories": [i.label for i in items if i.level == 2],
            # 自動化で「新しく出たもの」を比べるためのコードの一覧
            "codes": sorted(i.code for i in items),
            "items": [i.as_dict() for i in items],
            "report_time": state.report_time.isoformat() if state and state.report_time else None,
            "data_problems": list(state.problems) if state else [],
            "source_url": WARNING_PAGE,
        }
