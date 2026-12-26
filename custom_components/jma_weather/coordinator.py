"""取得の調整（アメダス・警報・雷5分ごと、気象庁の予報30分ごと、Open-Meteo 30分ごと）."""
from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
import logging
import zlib

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from homeassistant.util import dt as dt_util

from .api import JmaApi, JmaError, load_grid
from .const import (
    CONF_AREA,
    CONF_OFFICE,
    CONF_STATION,
    CONF_TEMP_STATION,
    CONF_WARNING_AREA,
    DOMAIN,
    FORECAST_INTERVAL,
    FORECAST_MAX_AGE,
    ANALYSIS_INTERVAL,
    ANALYSIS_MAX_AGE,
    GRID_INTERVAL,
    GRID_TIMEOUT,
    ISSUE_WARNINGS,
    OBSERVATION_MAX_AGE,
    OPEN_METEO_INTERVAL,
    THUNDER_MAX_AGE,
    UPDATE_INTERVAL,
    WARNING_MAX_AGE,
)
from .parse import (
    ANALYSIS_ZOOM,
    analysis_condition,
    analysis_tile_position,
    latest_analysis_time,
    png_palette_pixel,
    GRID_CONDITIONS,
    Forecast,
    GridForecast,
    GridStep,
    Observation,
    OpenMeteo,
    grid_level,
    grid_point_value,
    parse_forecast,
    parse_open_meteo,
    parse_target_times,
    utc_stamp,
)
from .thunder import (
    THUNDER_ZOOM,
    ThunderState,
    latest_thunder_time,
    thunder_pixels,
    thunder_state,
    tile_colors,
)
from .warnings import WarningFormatError, WarningState, parse_warnings

_LOGGER = logging.getLogger(__name__)

# Open-Meteo には timezone=Asia/Tokyo で要求する。時差の付かない時刻は HA の設定に関係なく日本時間
OPEN_METEO_TZ = timezone(timedelta(hours=9))

SOURCE_AMEDAS = "アメダス"
SOURCE_FORECAST = "気象庁の天気予報"
SOURCE_OPEN_METEO = "Open-Meteo"
SOURCE_GRID = "天気分布予報"
SOURCE_ANALYSIS = "推計気象分布"
SOURCE_THUNDER = "雷ナウキャスト"
SOURCE_WARNING = "警報・注意報"
SOURCE_WARNING_DATA = "警報・注意報のデータ"

# 天気分布予報の要素 → 読み方
_GRID_LEVEL = ("wm", "r3")
_GRID_POINT = ("temp_point", "min_temp_point", "max_temp_point")


def _extract(body: bytes, element: str, latitude: float, longitude: float):
    """（executor で実行）1枚を展開して、地点のマスの値だけ返す."""
    data = load_grid(body)
    if element in _GRID_LEVEL:
        return grid_level(data, latitude, longitude)
    return grid_point_value(data, latitude, longitude)


def _due(last: datetime | None, now: datetime, interval: timedelta) -> bool:
    """前回から interval たったか.

    更新は5分ごとなので、取得にかかった数秒の差で次の5分後まで延びないよう、1分早くても「たった」とみなす。
    """
    return last is None or now - last >= interval - timedelta(minutes=1)


@dataclass
class JmaData:
    observations: list[Observation]
    forecast: Forecast | None
    open_meteo: OpenMeteo | None
    grid: GridForecast | None = None
    # 推計気象分布の今の天気（新しいものだけ）と、その時刻
    analysis: str | None = None
    analysis_time: datetime | None = None
    # 警報・注意報（市区町村を設定していなければ None）
    warnings: WarningState | None = None
    # 雷の活動度（新しいものだけ）
    thunder: ThunderState | None = None
    problems: list[str] = field(default_factory=list)

    @property
    def has_weather(self) -> bool:
        """天気の元データが1つでもあるか."""
        return (
            any(o.temperature is not None for o in self.observations)
            or self.forecast is not None
            or self.open_meteo is not None
        )


class JmaCoordinator(DataUpdateCoordinator[JmaData]):
    config_entry: ConfigEntry

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry, api: JmaApi) -> None:
        super().__init__(
            hass,
            _LOGGER,
            name=DOMAIN,
            update_interval=UPDATE_INTERVAL,
            config_entry=entry,
        )
        self.api = api
        self._observations: list[Observation] = []
        self._forecast: Forecast | None = None
        self._forecast_at: datetime | None = None
        self._om: OpenMeteo | None = None
        self._om_at: datetime | None = None
        self._grid: GridForecast | None = None
        self._grid_checked: datetime | None = None
        self._warnings: WarningState | None = None
        self._analysis: str | None = None
        self._analysis_time: datetime | None = None
        self._analysis_key: tuple[str, str] | None = None  # (basetime, validtime)
        self._analysis_checked: datetime | None = None
        self._warnings_at: datetime | None = None
        self._warnings_ok: datetime | None = None  # 最後に取れた時刻（一度も無ければ、最初に試した時刻）
        self._thunder: ThunderState | None = None
        self._failing: dict[str, str] = {}

    @property
    def settings(self) -> dict:
        return {**self.config_entry.data, **self.config_entry.options}

    def _problem(self, source: str, message: str) -> None:
        if source not in self._failing:
            _LOGGER.warning("%s: %s", source, message)
        else:
            _LOGGER.debug("%s: %s", source, message)
        self._failing[source] = message

    def _recovered(self, source: str) -> None:
        if self._failing.pop(source, None) is not None:
            _LOGGER.info("%s: 回復しました", source)

    async def _update_observations(self, station: str) -> None:
        try:
            observations = await self.api.observations(station)
        except JmaError as err:
            self._problem(SOURCE_AMEDAS, f"取得に失敗しました（{err}）")
            return
        self._observations = observations
        if not any(o.temperature is not None for o in observations):
            # 欠測（保守など）か、データの形式が変わったか
            self._problem(
                SOURCE_AMEDAS,
                f"地点 {station} の気温がありません（欠測、またはデータの形式が変わった可能性）",
            )
        else:
            self._recovered(SOURCE_AMEDAS)

    async def _update_forecast(self, office: str, area: str, temp_station: str | None) -> None:
        try:
            raw = await self.api.forecast(office)
        except JmaError as err:
            self._problem(SOURCE_FORECAST, f"取得に失敗しました（{err}）")
            return
        try:
            forecast = parse_forecast(raw, area, temp_station)
        except (KeyError, TypeError, ValueError, IndexError, AttributeError) as err:
            self._problem(SOURCE_FORECAST, f"読み取れません（データの形式が変わった可能性: {err!r}）")
            return
        if forecast.area_name is None or not any(d.condition for d in forecast.days):
            self._problem(
                SOURCE_FORECAST,
                f"地域 {area} の予報が見つかりません（データの形式・地域コードが変わった可能性）",
            )
            return
        self._forecast = forecast
        self._forecast_at = dt_util.utcnow()
        self._recovered(SOURCE_FORECAST)

    async def _update_open_meteo(self) -> None:
        try:
            raw = await self.api.open_meteo(self.hass.config.latitude, self.hass.config.longitude)
        except JmaError as err:
            self._problem(SOURCE_OPEN_METEO, f"取得に失敗しました（{err}）")
            return
        try:
            om = parse_open_meteo(raw, OPEN_METEO_TZ)
        except (KeyError, TypeError, ValueError, IndexError, AttributeError) as err:
            self._problem(SOURCE_OPEN_METEO, f"読み取れません（{err!r}）")
            return
        self._om = om
        self._om_at = dt_util.utcnow()
        self._recovered(SOURCE_OPEN_METEO)

    async def _update_grid(self) -> None:
        lat, lon = self.hass.config.latitude, self.hass.config.longitude
        try:
            basetime, steps = parse_target_times(await self.api.grid_times())
        except JmaError as err:
            self._problem(SOURCE_GRID, f"取得に失敗しました（{err}）")
            return
        except (ValueError, TypeError) as err:
            self._problem(SOURCE_GRID, f"読み取れません（データの形式が変わった可能性: {err}）")
            return
        base = utc_stamp(basetime)
        if self._grid is not None and self._grid.basetime == base:
            self._recovered(SOURCE_GRID)  # 時刻の一覧は取れた（新しい発表は無い）
            return
        tz = dt_util.get_default_time_zone()
        grid_steps: list[GridStep] = []
        daily_min: dict = {}
        daily_max: dict = {}
        try:
            for validtime, elements in steps:
                end = utc_stamp(validtime).astimezone(tz)
                step = GridStep(end=end)
                for element in ("wm", "r3", "temp_point", "min_temp_point", "max_temp_point"):
                    if element not in elements:
                        continue
                    body = await self.api.grid_layer(basetime, validtime, element)
                    value = await self.hass.async_add_executor_job(
                        _extract, body, element, lat, lon
                    )
                    if element == "wm":
                        step.condition = GRID_CONDITIONS.get(value) if value else None
                        if value is None:
                            # 区分のどれにも入らない＝地点が予報の範囲外か、形式が変わった
                            raise ValueError(f"{validtime}: 地点のマスの天気がありません")
                    elif element == "r3":
                        step.rain_level = value
                    elif element == "temp_point":
                        step.temperature = value
                    elif element == "min_temp_point" and value is not None:
                        daily_min[end.date()] = value
                    elif element == "max_temp_point" and value is not None:
                        daily_max[end.date()] = value
                grid_steps.append(step)
        except JmaError as err:
            self._problem(SOURCE_GRID, f"取得に失敗しました（{err}）")
            return
        except (ValueError, TypeError, KeyError) as err:
            self._problem(SOURCE_GRID, f"読み取れません（データの形式が変わった可能性: {err}）")
            return
        if not any(s.condition for s in grid_steps):
            self._problem(SOURCE_GRID, "天気がありません（データの形式が変わった可能性）")
            return
        self._grid = GridForecast(
            basetime=base, steps=grid_steps, daily_min=daily_min, daily_max=daily_max
        )
        self._recovered(SOURCE_GRID)

    async def _update_analysis(self) -> None:
        lat, lon = self.hass.config.latitude, self.hass.config.longitude
        try:
            basetime, validtime = latest_analysis_time(await self.api.analysis_times())
        except JmaError as err:
            self._problem(SOURCE_ANALYSIS, f"取得に失敗しました（{err}）")
            return
        except (ValueError, TypeError) as err:
            self._problem(SOURCE_ANALYSIS, f"読み取れません（データの形式が変わった可能性: {err}）")
            return
        if self._analysis_key == (basetime, validtime):
            self._recovered(SOURCE_ANALYSIS)  # 時刻の一覧は取れた（新しい時刻は無い）
            return
        when = utc_stamp(validtime)
        x, y, px, py = analysis_tile_position(lat, lon)
        try:
            body = await self.api.analysis_tile(basetime, validtime, ANALYSIS_ZOOM, x, y)
            color = await self.hass.async_add_executor_job(png_palette_pixel, body, px, py)
            condition = analysis_condition(color)
        except JmaError as err:
            self._problem(SOURCE_ANALYSIS, f"取得に失敗しました（{err}）")
            return
        except (ValueError, TypeError, IndexError, zlib.error) as err:
            self._problem(SOURCE_ANALYSIS, f"読み取れません（データの形式が変わった可能性: {err}）")
            return
        if condition is None:
            # 透明＝地点が範囲外（海上など）か、データが無い
            self._problem(SOURCE_ANALYSIS, "地点の天気がありません（範囲外、またはデータなし）")
            return
        self._analysis = condition
        self._analysis_time = when
        self._analysis_key = (basetime, validtime)
        self._recovered(SOURCE_ANALYSIS)

    async def _update_thunder(self) -> None:
        try:
            basetime = latest_thunder_time(await self.api.thunder_times())
            when = utc_stamp(basetime)
            if self._thunder is None or self._thunder.time != when:
                pixels = thunder_pixels(self.hass.config.latitude, self.hass.config.longitude)
                colors = []
                for (x, y), wanted in pixels.items():
                    body = await self.api.thunder_tile(basetime, THUNDER_ZOOM, x, y)
                    colors += await self.hass.async_add_executor_job(tile_colors, body, wanted)
                self._thunder = thunder_state(when, colors)
        except JmaError as err:
            self._problem(SOURCE_THUNDER, f"取得に失敗しました（{err}）")
            return
        except (ValueError, TypeError, IndexError, zlib.error) as err:
            self._problem(SOURCE_THUNDER, f"読み取れません（データの形式が変わった可能性: {err}）")
            return
        except Exception as err:  # noqa: BLE001
            # 雷の読み取りの想定外の失敗で、天気まで使用不可にしない
            _LOGGER.exception("雷ナウキャストの読み取りで想定外のエラー")
            self._problem(SOURCE_THUNDER, f"読み取れません（想定外のエラー: {err!r}）")
            return
        if dt_util.utcnow() - when > THUNDER_MAX_AGE:
            self._problem(SOURCE_THUNDER, f"新しい解析がありません（最新は {when.isoformat()}）")
        elif self._thunder.unknown_colors:
            self._problem(SOURCE_THUNDER, f"知らない色 {self._thunder.unknown_colors}（活動度2として数えます）")
        else:
            self._recovered(SOURCE_THUNDER)

    async def _update_warnings(self, office: str, area: str) -> None:
        try:
            raw = await self.api.warnings(office)
        except JmaError as err:
            self._problem(SOURCE_WARNING, f"取得に失敗しました（{err}）")
            return
        try:
            state = parse_warnings(raw, area)
        except (WarningFormatError, TypeError, AttributeError, KeyError) as err:
            self._problem(
                SOURCE_WARNING, f"読み取れません（データの形式・市区町村コードが変わった可能性: {err}）"
            )
            return
        except Exception as err:  # noqa: BLE001
            # 警報の読み取りの想定外の失敗で、天気まで使用不可にしない
            _LOGGER.exception("警報・注意報の読み取りで想定外のエラー")
            self._problem(SOURCE_WARNING, f"読み取れません（想定外のエラー: {err!r}）")
            return
        self._warnings = state
        self._warnings_at = dt_util.utcnow()
        self._recovered(SOURCE_WARNING)
        # 一部の報に市区町村が無い・不明なコードなど（警報の判断はできている）
        if state.problems:
            self._problem(SOURCE_WARNING_DATA, "；".join(state.problems))
        else:
            self._recovered(SOURCE_WARNING_DATA)

    def _check_warnings_issue(self, now: datetime) -> None:
        """警報・注意報が取れない状態が続いたら「修理」に出し、取れたら消す.

        センサーが使用不可になるだけでは、警報が来ないことに気づきにくいため。
        """
        issue_id = f"{ISSUE_WARNINGS}_{self.config_entry.entry_id}"
        if self._warnings_at is not None and self._warnings_at >= now:
            self._warnings_ok = self._warnings_at
            ir.async_delete_issue(self.hass, DOMAIN, issue_id)
            return
        if self._warnings_ok is None:
            self._warnings_ok = now
        if now - self._warnings_ok > WARNING_MAX_AGE:
            ir.async_create_issue(
                self.hass,
                DOMAIN,
                issue_id,
                is_fixable=False,
                severity=ir.IssueSeverity.WARNING,
                translation_key=ISSUE_WARNINGS,
            )

    async def _async_update_data(self) -> JmaData:
        now = dt_util.utcnow()
        s = self.settings

        await self._update_observations(s[CONF_STATION])
        # 成功してから一定時間は取り直さない（失敗中は5分ごとに試す）
        if _due(self._forecast_at, now, FORECAST_INTERVAL):
            await self._update_forecast(s[CONF_OFFICE], s[CONF_AREA], s.get(CONF_TEMP_STATION))
        if _due(self._om_at, now, OPEN_METEO_INTERVAL):
            await self._update_open_meteo()
        warning_area = s.get(CONF_WARNING_AREA)
        if warning_area:
            await self._update_warnings(s[CONF_OFFICE], warning_area)
            self._check_warnings_issue(now)
        await self._update_thunder()
        if _due(self._analysis_checked, now, ANALYSIS_INTERVAL):
            self._analysis_checked = now
            await self._update_analysis()
        if _due(self._grid_checked, now, GRID_INTERVAL):
            self._grid_checked = now
            try:
                async with asyncio.timeout(GRID_TIMEOUT):
                    await self._update_grid()
            except TimeoutError:
                self._problem(SOURCE_GRID, f"取得に{GRID_TIMEOUT}秒より長くかかったためやめました")

        observations = [o for o in self._observations if now - o.time <= OBSERVATION_MAX_AGE]
        forecast = self._forecast if (
            self._forecast_at and now - self._forecast_at <= FORECAST_MAX_AGE
        ) else None
        om = self._om if self._om_at and now - self._om_at <= FORECAST_MAX_AGE else None
        # 天気分布予報は発表から24時間（最後の予報時刻まで）使う
        grid = self._grid if self._grid and now - self._grid.basetime <= timedelta(hours=24) else None

        # 推計気象分布は1時間ごと。90分より古ければ使わない（今の天気としては古すぎる）
        fresh = self._analysis_time is not None and now - self._analysis_time <= ANALYSIS_MAX_AGE
        analysis = self._analysis if fresh else None
        analysis_time = self._analysis_time if fresh else None

        # 警報・注意報は古いものを出し続けると危ないので、取れない状態が30分続いたら使わない
        warnings = self._warnings if (
            warning_area
            and self._warnings
            and self._warnings.area_code == warning_area
            and self._warnings_at
            and now - self._warnings_at <= WARNING_MAX_AGE
        ) else None

        # 雷の活動度も、古いものを出し続けない
        thunder = self._thunder if (
            self._thunder and now - self._thunder.time <= THUNDER_MAX_AGE
        ) else None

        data = JmaData(
            observations=observations,
            forecast=forecast,
            open_meteo=om,
            grid=grid,
            warnings=warnings,
            thunder=thunder,
            analysis=analysis,
            analysis_time=analysis_time,
            problems=[f"{k}: {v}" for k, v in self._failing.items()],
        )
        # 警報・注意報が取れていれば、天気が全部だめでも失敗にしない（警報のセンサーまで使用不可にしない）
        if not data.has_weather and warnings is None:
            raise UpdateFailed("アメダス・気象庁の天気予報・Open-Meteo のどれも取得できません")
        return data
