"""推計気象分布（天気）のタイルの読み取りのテスト."""
from pathlib import Path
import struct
import zlib

import pytest

from custom_components.jma_weather.parse import (
    CLEAR_NIGHT,
    CLOUDY,
    LIGHTNING_RAINY,
    Observation,
    RAINY,
    SNOWY,
    SNOWY_RAINY,
    SUNNY,
    analysis_condition,
    analysis_tile_position,
    current_condition,
    latest_analysis_time,
    png_palette_pixel,
)

FIXTURES = Path(__file__).parent / "fixtures"
# 札幌付近（自宅とは無関係の地点）の 2026-12-10 22:00 UTC のタイル（気象庁の推計気象分布）
SAPPORO = (43.06, 141.33)
TILE = "analysis_wthr_10_457_188.png"

PALETTE = [(255, 255, 255), (90, 90, 90), (255, 170, 0), (170, 170, 170),
           (0, 65, 255), (185, 235, 255), (242, 242, 255)]


def _chunk(kind: bytes, body: bytes) -> bytes:
    return struct.pack(">I", len(body)) + kind + body + struct.pack(">I", zlib.crc32(kind + body))


def _filter(line: bytes, prev: bytes, kind: int, bpp: int = 1) -> bytes:
    out = bytearray()
    for i, v in enumerate(line):
        a = line[i - bpp] if i >= bpp else 0
        b = prev[i]
        c = prev[i - bpp] if i >= bpp else 0
        if kind == 0:
            pred = 0
        elif kind == 1:
            pred = a
        elif kind == 2:
            pred = b
        elif kind == 3:
            pred = (a + b) >> 1
        else:
            p = a + b - c
            pa, pb, pc = abs(p - a), abs(p - b), abs(p - c)
            pred = a if pa <= pb and pa <= pc else (b if pb <= pc else c)
        out.append((v - pred) & 0xFF)
    return bytes(out)


def make_png(pixels: list[list[int]], depth: int = 4, filters=(0, 1, 2, 3, 4)) -> bytes:
    """パレット形式の PNG を作る（行ごとにフィルタを変える）."""
    h, w = len(pixels), len(pixels[0])
    stride = (w * depth + 7) // 8
    raw = bytearray()
    prev = bytes(stride)
    for r, row in enumerate(pixels):
        line = bytearray(stride)
        for x, v in enumerate(row):
            bit = x * depth
            line[bit // 8] |= v << (8 - depth - bit % 8)
        kind = filters[r % len(filters)]
        raw.append(kind)
        raw += _filter(bytes(line), prev, kind)
        prev = bytes(line)
    return (
        b"\x89PNG\r\n\x1a\n"
        + _chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, depth, 3, 0, 0, 0))
        + _chunk(b"PLTE", b"".join(bytes(c) for c in PALETTE))
        + _chunk(b"tRNS", bytes([0] + [255] * (len(PALETTE) - 1)))
        + _chunk(b"IDAT", zlib.compress(bytes(raw)))
        + _chunk(b"IEND", b"")
    )


def test_tile_position_uses_512px_tiles():
    # 512px のタイルなので、ズーム10でも1辺は 2^9 枚
    assert analysis_tile_position(*SAPPORO) == (457, 188, 1, 8)
    x, y, px, py = analysis_tile_position(0.0, 0.0)
    assert (x, y) == (256, 256) and (px, py) == (0, 0)


def test_real_tile():
    data = (FIXTURES / TILE).read_bytes()
    _, _, px, py = analysis_tile_position(*SAPPORO)
    color = png_palette_pixel(data, px, py)
    assert color == (170, 170, 170)
    assert analysis_condition(color) == CLOUDY


@pytest.mark.parametrize("depth", [4, 8])
def test_all_filters_round_trip(depth):
    w, h = 9, 10
    pixels = [[(x * 3 + y * 5) % len(PALETTE) for x in range(w)] for y in range(h)]
    data = make_png(pixels, depth)
    for y in range(h):
        for x in range(w):
            expected = None if pixels[y][x] == 0 else PALETTE[pixels[y][x]]
            assert png_palette_pixel(data, x, y) == expected, (x, y)


@pytest.mark.parametrize(("color", "condition"), [
    ((255, 170, 0), SUNNY), ((170, 170, 170), CLOUDY), ((0, 65, 255), RAINY),
    ((185, 235, 255), SNOWY_RAINY), ((242, 242, 255), SNOWY), (None, None),
])
def test_colors(color, condition):
    assert analysis_condition(color) == condition


def test_unknown_color():
    with pytest.raises(ValueError):
        analysis_condition((1, 2, 3))


@pytest.mark.parametrize("data", [
    b"not a png",
    b"\x89PNG\r\n\x1a\n" + _chunk(b"IHDR", struct.pack(">IIBBBBB", 2, 2, 8, 6, 0, 0, 0)),
])
def test_bad_png(data):
    with pytest.raises(ValueError):
        png_palette_pixel(data, 0, 0)


def test_pixel_outside():
    with pytest.raises(ValueError):
        png_palette_pixel(make_png([[1, 2]]), 5, 0)


def test_latest_time():
    data = [
        {"basetime": "20261210210000", "validtime": "20261210210000", "elements": ["temp", "wthr"]},
        {"basetime": "20261210220000", "validtime": "20261210220000", "elements": ["temp"]},
        {"basetime": "20261210200000", "validtime": "20261210200000", "elements": ["wthr"]},
    ]
    assert latest_analysis_time(data) == ("20261210210000", "20261210210000")
    with pytest.raises(ValueError):
        latest_analysis_time([])
    with pytest.raises(ValueError):
        latest_analysis_time({"x": 1})


def _obs(rain=0.0, sun=None, temp=5.0):
    from datetime import datetime
    return Observation(time=datetime(2026, 12, 10, 12, 0), temperature=temp, humidity=80,
                       wind_speed=1, wind_bearing=0, precipitation_10m=rain,
                       precipitation_1h=rain, sun_10m=sun)


def test_condition_daytime_sunshine_before_analysis():
    # 昼に日照の観測があれば、晴れ・くもりは日照（10分ごと）
    assert current_condition([_obs(sun=10)] * 3, SUNNY, 40.0, CLOUDY, 20) == (SUNNY, "amedas_sunshine")
    # 日照の観測が無い地点・朝夕は推計気象分布
    assert current_condition([_obs()] * 3, SUNNY, 40.0, CLOUDY, 20) == (CLOUDY, "jma_analysis")
    assert current_condition([_obs(sun=10)] * 3, SUNNY, 5.0, CLOUDY, 20) == (CLOUDY, "jma_analysis")


def test_condition_amedas_rain_first():
    assert current_condition([_obs(rain=1.0)], None, 40.0, SUNNY)[1] == "amedas_precipitation"


def test_condition_light_rain_from_analysis():
    # アメダスの雨量計では 0 でも（0.5mm 未満の弱い雨）、新しい推計気象分布が雨なら雨
    assert current_condition([_obs(sun=0)] * 3, CLOUDY, 40.0, RAINY, 20) == (RAINY, "jma_analysis")
    assert current_condition([], LIGHTNING_RAINY, 40.0, RAINY, 20) == (LIGHTNING_RAINY, "jma_analysis")


def test_condition_stale_rain_from_analysis_ends():
    # 推計が30分より古く、雨量計が0 → 止んだとしてくもり
    assert current_condition([_obs()] * 3, CLOUDY, -5.0, RAINY, 45) == (CLOUDY, "jma_analysis")
    assert current_condition([_obs()] * 3, SNOWY, -5.0, SNOWY_RAINY, 45) == (CLOUDY, "jma_analysis")
    assert current_condition([_obs()] * 3, CLOUDY, -5.0, RAINY, None) == (CLOUDY, "jma_analysis")
    # 雨量計が無い地点では推計の雨のまま
    assert current_condition([_obs(rain=None)] * 3, CLOUDY, -5.0, RAINY, 45) == (RAINY, "jma_analysis")
    assert current_condition([], CLOUDY, -5.0, SNOWY, 45) == (SNOWY, "jma_analysis")


def test_condition_night_clear():
    assert current_condition([_obs()], None, -20.0, SUNNY, 20) == (CLEAR_NIGHT, "jma_analysis")


def test_condition_without_analysis_unchanged():
    assert current_condition([_obs(sun=10)] * 3, None, 40.0)[1] == "amedas_sunshine"


def test_no_data_colour():
    assert analysis_condition((90, 90, 90)) is None


def _grey_alpha_png(alpha: int, w: int = 4, h: int = 3) -> bytes:
    raw = bytearray()
    prev = bytes(w * 2)
    for r in range(h):
        line = bytes([128, alpha] * w)
        kind = (1, 3, 4)[r % 3]
        raw.append(kind)
        raw += _filter(line, prev, kind, bpp=2)
        prev = line
    return (
        b"\x89PNG\r\n\x1a\n"
        + _chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 4, 0, 0, 0))
        + _chunk(b"IDAT", zlib.compress(bytes(raw)))
        + _chunk(b"IEND", b"")
    )


def test_blank_tile_is_no_data():
    # データの無いところは、全面透明の灰色＋透明度の PNG
    assert png_palette_pixel(_grey_alpha_png(0), 3, 2) is None
    with pytest.raises(ValueError):
        png_palette_pixel(_grey_alpha_png(255), 3, 2)
