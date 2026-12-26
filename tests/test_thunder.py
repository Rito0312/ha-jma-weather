"""雷ナウキャスト（雷の活動度）の読み取りのテスト（HA なしで動く）."""
from datetime import datetime, timezone
from pathlib import Path
import struct
import zlib

import pytest

from custom_components.jma_weather.thunder import (
    latest_thunder_time,
    thunder_pixels,
    thunder_state,
    tile_colors,
)

FIXTURES = Path(__file__).parent / "fixtures"
WHEN = datetime(2026, 12, 26, 4, 40, tzinfo=timezone.utc)
# 2026-12-26 04:40 UTC のタイル（気象庁の雷ナウキャスト）と、同じ時刻の落雷の位置（大阪湾）
TILE = "thunder_thns_8_224_101.png"
STRIKE = (34.386, 135.404)
SAPPORO = (43.06, 141.33)
YELLOW, ORANGE, RED, PURPLE = (250, 245, 0), (255, 170, 0), (255, 40, 0), (200, 0, 255)


def _chunk(kind, body):
    return struct.pack(">I", len(body)) + kind + body + struct.pack(">I", zlib.crc32(kind + body))


def rgba_png(pixels=None, size=256):
    """RGBA の PNG（何も無いタイルと同じ形式）. pixels は {(x, y): (r, g, b, a)}."""
    raw = bytearray((size * 4 + 1) * size)
    for (x, y), value in (pixels or {}).items():
        at = y * (size * 4 + 1) + 1 + x * 4
        raw[at:at + 4] = bytes(value)
    return (
        b"\x89PNG\r\n\x1a\n"
        + _chunk(b"IHDR", struct.pack(">IIBBBBB", size, size, 8, 6, 0, 0, 0))
        + _chunk(b"IDAT", zlib.compress(bytes(raw)))
        + _chunk(b"IEND", b"")
    )


def test_real_tile_at_strike():
    pixels = thunder_pixels(*STRIKE)
    assert list(pixels) == [(224, 101)]
    colors = tile_colors((FIXTURES / TILE).read_bytes(), pixels[(224, 101)])
    state = thunder_state(WHEN, colors)
    assert (state.level, state.home_level, state.distance_km) == (3, 3, 0.0)
    assert state.unknown_colors == []


def test_pixels_are_within_radius():
    pixels = [p for tile in thunder_pixels(*STRIKE).values() for p in tile]
    assert min(d for *_, d in pixels) == 0.0
    assert 4.5 < max(d for *_, d in pixels) <= 5.0
    # 1画素は約0.5km → 半径5km の円は約310画素
    assert 280 < len(pixels) < 340
    assert len(set(pixels)) == len(pixels)


def test_pixels_across_tiles():
    # 札幌はタイルの上下の境目に近い
    assert set(thunder_pixels(*SAPPORO)) == {(228, 93), (228, 94)}


def test_empty_tile():
    pixels = thunder_pixels(*STRIKE)[(224, 101)]
    assert tile_colors(rgba_png(), pixels) == []
    state = thunder_state(WHEN, [])
    assert (state.level, state.home_level, state.distance_km) == (0, 0, None)


def test_rgba_with_color():
    data = rgba_png({(3, 4): (*RED, 255), (5, 4): (*RED, 0)})
    assert tile_colors(data, [(3, 4, 1.0), (5, 4, 2.0), (6, 4, 3.0)]) == [(RED, 1.0)]


@pytest.mark.parametrize(("color", "level"), [(YELLOW, 1), (ORANGE, 2), (RED, 3), (PURPLE, 4)])
def test_levels(color, level):
    assert thunder_state(WHEN, [(color, 0.0)]).level == level


def test_nearest_ignores_possible_only():
    # 活動度1（可能性あり）は距離に数えない。一番高い活動度と、一番近い所は別々に見る
    state = thunder_state(WHEN, [(YELLOW, 0.0), (ORANGE, 2.34), (RED, 4.0)])
    assert (state.level, state.home_level, state.distance_km) == (3, 1, 2.3)
    assert thunder_state(WHEN, [(YELLOW, 1.0)]).distance_km is None


def test_unknown_color_counts_as_thunder():
    state = thunder_state(WHEN, [((1, 2, 3), 1.0)])
    assert state.level == 2 and state.unknown_colors == [(1, 2, 3)]


@pytest.mark.parametrize("data", [b"not a png", rgba_png(size=8), (FIXTURES / TILE).read_bytes()[:200]],
                         ids=["not-png", "size", "cut"])
def test_bad_tile(data):
    with pytest.raises((ValueError, zlib.error)):
        tile_colors(data, [(0, 0, 0.0)])


def test_latest_time_skips_forecast_and_other_elements():
    data = [
        {"basetime": "20261226045000", "validtime": "20261226050000", "elements": ["thns"]},
        {"basetime": "20261226045500", "validtime": "20261226045500", "elements": ["liden"]},
        {"basetime": "20261226044000", "validtime": "20261226044000", "elements": ["thns", "liden"]},
        {"basetime": "20261226045000", "validtime": "20261226045000", "elements": ["thns"]},
        "壊れた行",
    ]
    assert latest_thunder_time(data) == "20261226045000"


@pytest.mark.parametrize("data", [{}, [], [{"basetime": "1", "validtime": "1", "elements": None}]])
def test_latest_time_bad(data):
    with pytest.raises(ValueError):
        latest_thunder_time(data)
