"""気象警報・注意報（2026年5月29日からの新しい体系、r8 形式）を読む（HA に依存しない部分）.

元データ: https://www.jma.go.jp/bosai/warning/data/r8/{府県予報区コード}.json
（気象庁の警報・注意報のページが読み込んでいる JSON。公式の API ではない）

- 報（dataTypeCode が VPWW55 など）の配列。報の種類ごとに最新の1つが入っている
- 報ごとに warning.class20Items（市区町村）があり、kinds に {code, status, additions?} が並ぶ
- status: 発表・継続 は発表中、解除 は解除済み（記録として何か月も残る）、
  「発表警報・注意報はなし」は code が無い。気象庁のページと同じく「解除」以外はすべて発表中として扱う
  （「特別警報から危険警報」のような切り替えの状態が来ても見落とさないため）
- 河川の氾濫（氾濫危険警報など）は別のファイルで、ここでは扱わない
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any

_JST = timezone(timedelta(hours=9))

# よく見る発表中の状態（これ以外の発表中の状態は problems に記録する）
KNOWN_ACTIVE_STATUSES = frozenset({"発表", "継続"})
LIFTED = "解除"
NONE_ISSUED = "発表警報・注意報はなし"

# 表に無いコードの段階。新しい種類を見落とさないよう、警報と同じに扱う
UNKNOWN_LEVEL = 3

# 報の種類
REPORT_TYPES = {
    "VPWW55": "大雨",
    "VPWW56": "土砂災害",
    "VPWW57": "高潮",
    "VPWW58": "暴風（雪）",
    "VPWW59": "波浪",
    "VPWW60": "大雪",
    "VPWW61": "その他の注意報",
}

# 種類のコード → (名前, 段階)
# 段階: 5=特別警報, 4=危険警報, 3=警報, 2=注意報（気象庁の警報のページのスクリプトの表と同じ）
# 大雨・土砂災害・高潮だけが警戒レベルと対応し、名前に「レベル」が付く
WARNING_CODES: dict[str, tuple[str, int]] = {
    "33": ("レベル５大雨特別警報", 5),
    "43": ("レベル４大雨危険警報", 4),
    "03": ("レベル３大雨警報", 3),
    "10": ("レベル２大雨注意報", 2),
    "39": ("レベル５土砂災害特別警報", 5),
    "49": ("レベル４土砂災害危険警報", 4),
    "09": ("レベル３土砂災害警報", 3),
    "29": ("レベル２土砂災害注意報", 2),
    "38": ("レベル５高潮特別警報", 5),
    "48": ("レベル４高潮危険警報", 4),
    "08": ("レベル３高潮警報", 3),
    "19": ("レベル２高潮注意報", 2),
    "35": ("暴風特別警報", 5),
    "05": ("暴風警報", 3),
    "15": ("強風注意報", 2),
    "32": ("暴風雪特別警報", 5),
    "02": ("暴風雪警報", 3),
    "13": ("風雪注意報", 2),
    "36": ("大雪特別警報", 5),
    "06": ("大雪警報", 3),
    "12": ("大雪注意報", 2),
    "37": ("波浪特別警報", 5),
    "07": ("波浪警報", 3),
    "16": ("波浪注意報", 2),
    "14": ("雷注意報", 2),
    "17": ("融雪注意報", 2),
    "20": ("濃霧注意報", 2),
    "21": ("乾燥注意報", 2),
    "22": ("なだれ注意報", 2),
    "23": ("低温注意報", 2),
    "24": ("霜注意報", 2),
    "25": ("着氷注意報", 2),
    "26": ("着雪注意報", 2),
}

LEVEL_NAMES = {5: "特別警報", 4: "危険警報", 3: "警報", 2: "注意報"}


class WarningFormatError(ValueError):
    """データの形が想定と違う."""


@dataclass
class WarningItem:
    """発表中の警報・注意報1つ."""

    code: str
    name: str
    level: int
    known: bool  # 表にあるコードか
    status: str
    report_type: str  # VPWW55 など
    report_time: datetime | None
    additions: list[str] = field(default_factory=list)

    @property
    def label(self) -> str:
        """表示用の名前（付加事項があれば「雷注意報（竜巻）」のように付ける）."""
        if self.additions:
            return f"{self.name}（{'・'.join(self.additions)}）"
        return self.name

    def as_dict(self) -> dict[str, Any]:
        return {
            "code": self.code,
            "name": self.name,
            "level": self.level,
            "kind": LEVEL_NAMES.get(self.level) if self.known else "不明",
            "known": self.known,
            "status": self.status,
            "additions": list(self.additions),
            "report_type": self.report_type,
            "report_time": self.report_time.isoformat() if self.report_time else None,
        }


@dataclass
class WarningState:
    """1つの市区町村の、いま発表中の警報・注意報."""

    area_code: str
    items: list[WarningItem]
    report_time: datetime | None  # 読んだ報の中で一番新しい発表時刻
    # 気になった点（不明なコード・状態、市区町村が見つからない報など）
    problems: list[str] = field(default_factory=list)

    @property
    def level(self) -> int:
        """発表中のものの一番高い段階（無ければ 0）. 表に無いコードは警報（3）として数える."""
        return max((i.level for i in self.items), default=0)

    def sorted_items(self) -> list[WarningItem]:
        """段階の高い順（同じ段階はコード順）."""
        return sorted(self.items, key=lambda i: (-i.level, i.code))

    @property
    def summary(self) -> str:
        if not self.items:
            return "なし"
        return "、".join(i.label for i in self.sorted_items())


def _report_time(report: dict) -> datetime | None:
    value = report.get("reportDatetime")
    if not isinstance(value, str):
        return None
    try:
        when = datetime.fromisoformat(value)
    except ValueError:
        return None
    # 時差の無い時刻が混ざっても比べられるように、日本時間とみなす
    return when.replace(tzinfo=_JST) if when.tzinfo is None else when


def _code(value: Any) -> str | None:
    """種類のコードは2文字の文字列（"03"）. 数値で来ても読む."""
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return f"{value:02d}" if value >= 0 else None
    if isinstance(value, str) and value.strip():
        return value.strip().zfill(2)
    return None


def _additions(value: Any) -> list[str]:
    """付加事項（["竜巻"] など）. 形が違っても警報そのものは落とさない."""
    if isinstance(value, str):
        return [value] if value else []
    if isinstance(value, list):
        return [str(a) for a in value if a]
    return []


def parse_warnings(data: Any, area_code: str) -> WarningState:
    """r8 形式の府県のファイルから、1つの市区町村（class20）の発表中の警報・注意報を取り出す.

    データ全体の形が違うときは WarningFormatError。
    どの報にもその市区町村が無いときも WarningFormatError（コードの誤り・変更の可能性）。
    一部の報に無いだけなら problems に書いて、残りの報で判断する。
    """
    if not isinstance(data, list):
        raise WarningFormatError("報の配列ではありません")
    # コードごとに、一番新しい報の項目（解除も含めて比べ、最後に解除を除く）
    latest_by_code: dict[str, tuple[datetime | None, dict, str]] = {}
    problems: list[str] = []
    found = False
    latest: datetime | None = None
    seen_reports = 0
    for report in data:
        if not isinstance(report, dict):
            continue
        warning = report.get("warning")
        if not isinstance(warning, dict):
            continue
        seen_reports += 1
        report_type = str(report.get("dataTypeCode", ""))
        when = _report_time(report)
        if when is not None and (latest is None or when > latest):
            latest = when
        area = next(
            (
                a for a in warning.get("class20Items") or []
                if isinstance(a, dict) and str(a.get("areaCode")) == area_code
            ),
            None,
        )
        if area is None:
            # 内陸の市区町村は高潮・波浪の報に載らないことがあるので、問題にはしない
            # （どの報にも無いときだけ WarningFormatError）
            continue
        found = True
        for kind in area.get("kinds") or []:
            if not isinstance(kind, dict):
                continue
            status = kind.get("status")
            if status == NONE_ISSUED:
                continue
            code = _code(kind.get("code"))
            if code is None:
                if status != LIFTED:
                    problems.append(f"{report_type}: 状態 {status!r} なのにコードがありません")
                continue
            current = latest_by_code.get(code)
            if current is None or (
                when is not None and (current[0] is None or when > current[0])
            ):
                latest_by_code[code] = (when, kind, report_type)

    items: list[WarningItem] = []
    for code, (when, kind, report_type) in latest_by_code.items():
        status = kind.get("status")
        if status == LIFTED:
            continue
        if status not in KNOWN_ACTIVE_STATUSES:
            # 気象庁のページと同じく発表中として扱い、気づけるように記録する
            problems.append(f"{report_type}: 見慣れない状態 {status!r}（コード {code}、発表中として扱う）")
        entry = WARNING_CODES.get(code)
        if entry is None:
            problems.append(f"{report_type}: 不明なコード {code}（警報として扱う）")
            name, level, known = f"不明な警報・注意報（コード {code}）", UNKNOWN_LEVEL, False
        else:
            (name, level), known = entry, True
        items.append(
            WarningItem(
                code=code,
                name=name,
                level=level,
                known=known,
                status=str(status),
                report_type=report_type,
                report_time=when,
                additions=_additions(kind.get("additions")),
            )
        )
    if seen_reports == 0:
        raise WarningFormatError("報がありません")
    if not found:
        raise WarningFormatError(f"どの報にも市区町村 {area_code} がありません")
    return WarningState(
        area_code=area_code, items=items, report_time=latest, problems=problems
    )


def municipalities(area_table: Any, office: str) -> list[tuple[str, str]]:
    """area.json から、府県（office）に属する市区町村（class20）の [(コード, 名前)].

    class20 → class15 → class10 → office とたどる。
    """
    if not isinstance(area_table, dict):
        return []
    class10s = area_table.get("class10s") or {}
    class15s = area_table.get("class15s") or {}
    class20s = area_table.get("class20s") or {}
    result = []
    for code, info in class20s.items():
        if not isinstance(info, dict):
            continue
        parent = info.get("parent")
        c15 = class15s.get(parent) if isinstance(parent, str) else None
        parent = c15.get("parent") if isinstance(c15, dict) else None
        c10 = class10s.get(parent) if isinstance(parent, str) else None
        if isinstance(c10, dict) and c10.get("parent") == office:
            result.append((str(code), str(info.get("name", code))))
    result.sort(key=lambda x: x[0])
    return result
