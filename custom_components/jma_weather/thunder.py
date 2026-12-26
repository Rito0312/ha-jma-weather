"""雷ナウキャスト（雷の活動度、1km・10分ごと）の地図タイルの読み取り.

https://www.jma.go.jp/bosai/nowc/ が読む地図タイル（PNG）から、自宅の周りの活動度を読む。
活動度と色は「雷ナウキャストの見方」の表（https://www.jma.go.jp/jma/kishou/know/toppuu/thunder2-2.html）
と、実際のタイルの色で確認した。
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
import math
from typing import Any

from .parse import palette_index, png_rows, read_png

# タイルは 256px。ズームは 4・6・8 にだけ中身があり、ほかは雷があっても全面透明の画像が
# HTTP 200 で返る（2026-12-26 に落雷の位置で確認）。8 は中緯度で1画素が約0.5km
THUNDER_ZOOM = 8
THUNDER_TILE = 256
# 自宅からこの距離までの一番高い活動度を見る
THUNDER_RADIUS_KM = 5.0

THUNDER_COLORS = {
    (250, 245, 0): 1,  # 雷可能性あり
    (255, 170, 0): 2,  # 雷あり
    (255, 40, 0): 3,   # やや激しい雷
    (200, 0, 255): 4,  # 激しい雷
}
# 表に無い色が来たら、見落とさないように「雷あり」として数える（問題としても出す）
THUNDER_UNKNOWN_LEVEL = 2

THUNDER_NAMES = {0: "なし", 1: "雷可能性あり", 2: "雷あり", 3: "やや激しい雷", 4: "激しい雷"}

# ズーム0・緯度0度での1画素の長さ（km）。256px のタイル
_KM_PER_PIXEL = 2 * math.pi * 6378.137 / THUNDER_TILE

Color = tuple[int, int, int]


@dataclass
class ThunderState:
    """自宅の周りの活動度."""

    time: datetime
    level: int  # 半径の中で一番高い活動度（0=なし）
    home_level: int  # 自宅の地点の活動度
    distance_km: float | None  # 活動度2以上の一番近い所までの距離（無ければ None）
    unknown_colors: list[Color]


def latest_thunder_time(data: Any) -> str:
    """targetTimes_N3 から、活動度（thns）の最新の解析の時刻（予測は basetime と validtime が違う）."""
    if not isinstance(data, list):
        raise ValueError("targetTimes: unexpected format")
    times = [
        r["basetime"] for r in data
        if isinstance(r, dict) and isinstance(r.get("basetime"), str)
        and r["basetime"] == r.get("validtime") and "thns" in (r.get("elements") or [])
    ]
    if not times:
        raise ValueError("targetTimes: 雷の活動度の時刻がありません")
    return max(times)


def thunder_pixels(
    latitude: float, longitude: float, radius_km: float = THUNDER_RADIUS_KM, zoom: int = THUNDER_ZOOM
) -> dict[tuple[int, int], list[tuple[int, int, float]]]:
    """半径の中の画素. タイル (x, y) → [(px, py, 自宅からの距離 km), ...]."""
    size = 2**zoom * THUNDER_TILE
    lat = math.radians(latitude)
    fx = (longitude + 180.0) / 360.0 * size
    fy = (1.0 - math.asinh(math.tan(lat)) / math.pi) / 2.0 * size
    km = _KM_PER_PIXEL * math.cos(lat) / 2**zoom
    hx, hy = int(fx), int(fy)
    reach = int(radius_km / km) + 1
    result: dict[tuple[int, int], list[tuple[int, int, float]]] = {}
    for gy in range(max(0, hy - reach), min(size, hy + reach + 1)):
        for gx in range(hx - reach, hx + reach + 1):
            if (gx, gy) == (hx, hy):
                distance = 0.0
            else:
                distance = math.hypot(gx + 0.5 - fx, gy + 0.5 - fy) * km
                if distance > radius_km:
                    continue
            wx = gx % size
            tile = (wx // THUNDER_TILE, gy // THUNDER_TILE)
            result.setdefault(tile, []).append((wx % THUNDER_TILE, gy % THUNDER_TILE, distance))
    return result


def tile_colors(data: bytes, pixels: list[tuple[int, int, float]]) -> list[tuple[Color, float]]:
    """タイルのうち、指定した画素の (色, 距離)。透明な画素は含めない. 想定外の形式は ValueError.

    活動度のある所はパレット形式、何も無いタイルは全面透明の RGBA が返る。
    """
    png = read_png(data)
    palette_png = png.color_type == 3 and png.depth in (1, 2, 4, 8) and png.palette
    rgba = png.color_type == 6 and png.depth == 8
    if png.interlace != 0 or not (palette_png or rgba):
        raise ValueError(
            f"想定外の PNG（色の形式 {png.color_type}、ビット数 {png.depth}、インターレース {png.interlace}）"
        )
    if (png.width, png.height) != (THUNDER_TILE, THUNDER_TILE):
        raise ValueError(f"タイルの大きさが違います（{png.width}×{png.height}）")
    if not pixels:
        return []
    wanted: dict[int, list[tuple[int, float]]] = {}
    for px, py, distance in pixels:
        wanted.setdefault(py, []).append((px, distance))
    bits = 32 if rgba else png.depth
    found: list[tuple[Color, float]] = []
    lines = png_rows(png.idat, (png.width * bits + 7) // 8, max(1, bits // 8), max(wanted) + 1)
    for row, line in enumerate(lines):
        for px, distance in wanted.get(row, ()):
            if rgba:
                r, g, b, a = line[px * 4:px * 4 + 4]
                if a:
                    found.append(((r, g, b), distance))
                continue
            index = palette_index(line, px, png.depth)
            if index >= len(png.palette):
                raise ValueError("パレットの範囲外の色です")
            if index >= len(png.alpha) or png.alpha[index]:
                found.append((png.palette[index], distance))
    return found


def thunder_state(time: datetime, colors: list[tuple[Color, float]]) -> ThunderState:
    """画素の色から、自宅の周りの活動度をまとめる."""
    level = home = 0
    nearest: float | None = None
    unknown: set[Color] = set()
    for color, distance in colors:
        value = THUNDER_COLORS.get(color)
        if value is None:
            unknown.add(color)
            value = THUNDER_UNKNOWN_LEVEL
        level = max(level, value)
        if distance == 0.0:
            home = value
        if value >= 2 and (nearest is None or distance < nearest):
            nearest = distance
    return ThunderState(
        time=time,
        level=level,
        home_level=home,
        distance_km=None if nearest is None else round(nearest, 1),
        unknown_colors=sorted(unknown),
    )
