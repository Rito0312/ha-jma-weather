"""定数."""
from datetime import timedelta

DOMAIN = "jma_weather"

CONF_OFFICE = "office"
CONF_AREA = "area"
CONF_STATION = "station"
CONF_TEMP_SOURCE = "temp_source"
CONF_TEMP_STATION = "temp_station"
# 警報・注意報を見る市区町村（class20 のコード）。空なら警報・注意報のセンサーを作らない
CONF_WARNING_AREA = "warning_area"
CONF_WARNING_AREA_NAME = "warning_area_name"
# 「修理」に出す問題: 警報・注意報が WARNING_MAX_AGE より長く取れていない
ISSUE_WARNINGS = "warnings_unavailable"

TEMP_SOURCE_OPEN_METEO = "open_meteo"
TEMP_SOURCE_JMA = "jma"

BASE = "https://www.jma.go.jp/bosai"
URL_AREA = f"{BASE}/common/const/area.json"
URL_AMEDAS_TABLE = f"{BASE}/amedas/const/amedastable.json"
URL_AMEDAS_LATEST = f"{BASE}/amedas/data/latest_time.txt"
URL_AMEDAS_POINT = BASE + "/amedas/data/point/{station}/{name}.json"
URL_FORECAST = BASE + "/forecast/data/forecast/{office}.json"
URL_OPEN_METEO = "https://api.open-meteo.com/v1/forecast"
URL_GRID_TIMES = f"{BASE}/jmatile/data/wdist/targetTimes.json"
# 警報・注意報（2026年5月29日からの体系）。旧 warning/data/warning/ は 2026-05-28 で止まっている
URL_WARNING = BASE + "/warning/data/r8/{office}.json"
# 推計気象分布（今の天気の推計、1km・1時間ごと）
URL_ANALYSIS_TIMES = f"{BASE}/jmatile/data/suikeikishou/targetTimes.json"
URL_ANALYSIS_TILE = (
    BASE + "/jmatile/data/suikeikishou/{basetime}/none/{validtime}/surf/wthr/{z}/{x}/{y}.png"
)
URL_GRID = BASE + "/jmatile/data/wdist/{basetime}/none/{validtime}/surf/{element}/data.geojson"

# 雷ナウキャスト（雷の活動度、1km・10分ごと）。N3 は雷・竜巻の時刻の一覧
URL_THUNDER_TIMES = f"{BASE}/jmatile/data/nowc/targetTimes_N3.json"
URL_THUNDER_TILE = (
    BASE + "/jmatile/data/nowc/{basetime}/none/{validtime}/surf/thns/{z}/{x}/{y}.png"
)

UPDATE_INTERVAL = timedelta(minutes=5)
FORECAST_INTERVAL = timedelta(minutes=30)
OPEN_METEO_INTERVAL = timedelta(minutes=30)
# 天気分布予報の発表（5・11・17時）を確認する間隔
GRID_INTERVAL = timedelta(minutes=15)
# 推計気象分布の新しい時刻を確認する間隔（毎正時の分が約20分後に出る）
ANALYSIS_INTERVAL = timedelta(minutes=10)
# 推計気象分布がこれより古ければ使わない
ANALYSIS_MAX_AGE = timedelta(minutes=90)
# 観測がこれより古ければ使わない
OBSERVATION_MAX_AGE = timedelta(hours=2)
# 予報・Open-Meteo の取得に失敗しても、これより新しければ前回の値を使う
FORECAST_MAX_AGE = timedelta(hours=12)
# 警報・注意報の取得に失敗しても、これより新しければ前回の値を使う
WARNING_MAX_AGE = timedelta(minutes=30)
# 雷の活動度がこれより古ければ使わない（10分ごと、約4分後に出る）
THUNDER_MAX_AGE = timedelta(minutes=30)
REQUEST_TIMEOUT = 20
# 天気分布予報（約40ファイル）の取得全体の上限（秒）。遅いときに警報・天気の更新を待たせない
GRID_TIMEOUT = 60
