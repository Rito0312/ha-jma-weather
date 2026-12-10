"""気象警報・注意報（r8 形式）の読み取りのテスト."""
import json
from pathlib import Path

import pytest

from custom_components.jma_weather.warnings import (
    WARNING_CODES,
    WarningFormatError,
    municipalities,
    parse_warnings,
)

FIXTURES = Path(__file__).parent / "fixtures"


def load(name):
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


def report(data_type, time, areas, area_code="0000001"):
    """area_code の市区町村に kinds を持つ報を1つ作る."""
    return {
        "dataTypeCode": data_type,
        "reportDatetime": time,
        "infoType": "発表",
        "warning": {
            "class10Items": [],
            "class20Items": [{"areaCode": code, "kinds": kinds} for code, kinds in areas.items()],
        },
    }


def test_real_file_active_advisory():
    state = parse_warnings(load("warning_r8_016000.json"), "0110000")
    assert [i.code for i in state.items] == ["26"]
    assert state.summary == "着雪注意報"
    assert state.level == 2
    assert state.problems == []
    assert state.report_time.isoformat() == "2026-12-11T04:06:00+09:00"
    item = state.items[0]
    assert item.report_type == "VPWW61"
    assert item.as_dict()["kind"] == "注意報"


def test_real_file_lifted_is_not_active():
    # 大雪注意報は「解除」、波浪注意報も「解除」→ 着雪注意報だけ
    state = parse_warnings(load("warning_r8_016000.json"), "0121700")
    assert [i.code for i in state.items] == ["26"]


def test_levels_order_and_additions():
    data = [
        report("VPWW55", "2026-07-01T10:00:00+09:00",
               {"0000001": [{"code": "03", "status": "継続"}]}),
        report("VPWW58", "2026-07-01T11:00:00+09:00",
               {"0000001": [{"code": "05", "status": "発表"}]}),
        report("VPWW61", "2026-07-01T09:00:00+09:00",
               {"0000001": [{"code": "14", "status": "発表", "additions": ["竜巻"]},
                            {"code": "21", "status": "解除"}]}),
    ]
    state = parse_warnings(data, "0000001")
    assert state.summary == "レベル３大雨警報、暴風警報、雷注意報（竜巻）"
    assert state.level == 3
    assert state.report_time.isoformat() == "2026-07-01T11:00:00+09:00"
    thunder = next(i for i in state.items if i.code == "14")
    assert thunder.additions == ["竜巻"]


@pytest.mark.parametrize(("code", "level"), [("33", 5), ("43", 4), ("49", 4), ("35", 5), ("02", 3)])
def test_special_and_danger_levels(code, level):
    data = [report("VPWW55", "2026-07-01T10:00:00+09:00",
                   {"0000001": [{"code": code, "status": "発表"}]})]
    state = parse_warnings(data, "0000001")
    assert state.level == level
    assert state.summary == WARNING_CODES[code][0]


def test_none_issued():
    data = [report("VPWW55", "2026-07-01T10:00:00+09:00",
                   {"0000001": [{"status": "発表警報・注意報はなし"}]})]
    state = parse_warnings(data, "0000001")
    assert state.items == []
    assert state.summary == "なし"
    assert state.level == 0


def test_unknown_code_and_status_are_reported():
    data = [report("VPWW61", "2026-07-01T10:00:00+09:00",
                   {"0000001": [{"code": "99", "status": "発表"},
                                {"code": "21", "status": "発表"}]})]
    state = parse_warnings(data, "0000001")
    # 表に無いコードは一覧に残し、見落とさないよう警報（3）として数える
    assert {i.code for i in state.items} == {"99", "21"}
    assert state.level == 3
    unknown = next(i for i in state.items if i.code == "99")
    assert not unknown.known and unknown.as_dict()["kind"] == "不明"
    assert state.summary.startswith("不明な警報・注意報（コード 99）")
    assert any("不明なコード 99" in p for p in state.problems)


def test_transition_status_is_active():
    # 気象庁のページと同じく「解除」以外は発表中（特別警報から危険警報への切り替えなど）
    data = [report("VPWW55", "2026-07-01T10:00:00+09:00",
                   {"0000001": [{"code": "43", "status": "特別警報から危険警報"}]})]
    state = parse_warnings(data, "0000001")
    assert state.level == 4
    assert state.summary == "レベル４大雨危険警報"
    assert any("見慣れない状態" in p for p in state.problems)


def test_newer_lift_wins_over_older_issue():
    data = [
        report("VPWW61", "2026-07-01T10:00:00+09:00",
               {"0000001": [{"code": "14", "status": "発表"}]}),
        report("VPWW55", "2026-07-01T12:00:00+09:00",
               {"0000001": [{"code": "14", "status": "解除"}]}),
    ]
    assert parse_warnings(data, "0000001").items == []
    # 逆（新しい報で発表）なら発表中
    data[1]["warning"]["class20Items"][0]["kinds"][0]["status"] = "発表"
    data[0]["warning"]["class20Items"][0]["kinds"][0]["status"] = "解除"
    assert [i.code for i in parse_warnings(data, "0000001").items] == ["14"]


def test_area_missing_in_one_report():
    data = [
        report("VPWW55", "2026-07-01T10:00:00+09:00",
               {"0000001": [{"code": "10", "status": "発表"}]}),
        report("VPWW58", "2026-07-01T10:00:00+09:00",
               {"0000002": [{"code": "05", "status": "発表"}]}),
    ]
    state = parse_warnings(data, "0000001")
    assert state.summary == "レベル２大雨注意報"
    assert state.problems == ["VPWW58: 市区町村 0000001 がありません"]


def test_area_missing_everywhere():
    with pytest.raises(WarningFormatError):
        parse_warnings(load("warning_r8_016000.json"), "9999999")


@pytest.mark.parametrize("data", [{}, [], [1, "x"], [{"dataTypeCode": "VPWW55"}]])
def test_bad_format(data):
    with pytest.raises(WarningFormatError):
        parse_warnings(data, "0000001")


@pytest.mark.parametrize("code", [3, "3", " 03"])
def test_code_as_number_is_read(code):
    # 本来は "03" の文字列。数値などで来ても発表中の警報を落とさない
    data = [report("VPWW55", "2026-07-01T10:00:00+09:00",
                   {"0000001": [{"code": code, "status": "発表"}]})]
    state = parse_warnings(data, "0000001")
    assert state.summary == "レベル３大雨警報"


def test_active_without_code_is_reported():
    data = [report("VPWW55", "2026-07-01T10:00:00+09:00",
                   {"0000001": [{"status": "発表"}]})]
    state = parse_warnings(data, "0000001")
    assert state.items == []
    assert state.problems


def test_municipalities():
    table = {
        "class10s": {"016010": {"parent": "016000"}, "270001": {"parent": "270000"}},
        "class15s": {"016011": {"parent": "016010"}, "270011": {"parent": "270001"}},
        "class20s": {
            "0121700": {"name": "江別市", "parent": "016011"},
            "0110000": {"name": "札幌市", "parent": "016011"},
            "2710000": {"name": "大阪市", "parent": "270011"},
            "broken": "x",
            "bad_parent": {"name": "?", "parent": ["016011"]},
        },
    }
    assert municipalities(table, "016000") == [("0110000", "札幌市"), ("0121700", "江別市")]
    assert municipalities(table, "999999") == []
    assert municipalities(None, "016000") == []


def test_odd_fields_do_not_drop_warning():
    data = [
        report("VPWW55", "2026-07-01T10:00:00",  # 時差なし
               {"0000001": [{"code": "03", "status": "発表", "additions": 5}]}),
        report("VPWW61", "2026-07-01T11:00:00+09:00",
               {"0000001": [{"code": "14", "status": "発表", "additions": "竜巻"}]}),
    ]
    state = parse_warnings(data, "0000001")
    assert state.summary == "レベル３大雨警報、雷注意報（竜巻）"
    assert state.report_time.isoformat() == "2026-07-01T11:00:00+09:00"
