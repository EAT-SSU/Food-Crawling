import json
from datetime import datetime
from pathlib import Path

import pytest

from functions.scraper import (
    AMBIGUOUS_EMPTY,
    API_FAILURE,
    EXPECTED_EMPTY,
    SUCCESS,
    HolidayError,
    ScraperError,
    SourceParseError,
    fetch_meals,
    has_price_marker,
    parse_dormitory_html,
    parse_menu_html,
    parse_soongguri_html,
)


ROOT = Path(__file__).resolve().parents[1]
FIXTURES = ROOT / "tests/fixtures/characterization"
SOURCE = json.loads((FIXTURES / "source_contracts.json").read_text(encoding="utf-8"))


@pytest.mark.parametrize("restaurant", ["DODAM", "HAKSIK", "FACULTY"])
def test_soongguri_characterization_fixtures_use_one_parser(restaurant):
    expected = SOURCE[restaurant]
    html = (FIXTURES / f"{restaurant.lower()}.html").read_text(encoding="utf-8")

    records = parse_menu_html(html, restaurant, [expected["date"]])

    assert {record.source_slot: record.raw_text for record in records} == expected["menu_texts"]
    assert {record.source_slot: record.outcome for record in records} == expected["slot_outcomes"]
    assert all(record.date == expected["date"] for record in records)
    assert all(record.restaurant == restaurant for record in records)


@pytest.mark.parametrize(
    ("restaurant", "expected_evidence"),
    [
        ("DODAM", {"중식1": ("Spicy Pork",), "석식1": ("Pork Cutlet",)}),
        ("HAKSIK", {"중식1": ("Bibimbap",), "석식1": ("One Dollar Breakfast",)}),
        ("FACULTY", {"중식1": ("Beef Bulgogi",)}),
    ],
)
def test_soongguri_source_english_is_extracted_verbatim(restaurant, expected_evidence):
    html = (FIXTURES / f"{restaurant.lower()}.html").read_text(encoding="utf-8")

    records = parse_soongguri_html(html, SOURCE[restaurant]["date"], restaurant)

    assert {record.source_slot: record.source_english for record in records} == expected_evidence
    for record in records:
        assert record.source_english_evidence == record.source_english
        assert all(evidence in record.raw_text for evidence in record.source_english)


def test_dormitory_characterization_fixture_selects_requested_dates():
    expected = SOURCE["DORMITORY"]
    html = (FIXTURES / "dormitory.html").read_text(encoding="utf-8")

    records = parse_dormitory_html(html, expected["dates"])

    by_date = {
        date: [record for record in records if record.date == date]
        for date in expected["dates"]
    }
    assert [
        {
            record.source_slot: record.raw_text
            for record in by_date[date]
            if record.outcome == SUCCESS
        }
        for date in expected["dates"]
    ] == expected["menu_texts"]
    assert [
        {record.source_slot: record.outcome for record in by_date[date]}
        for date in expected["dates"]
    ] == expected["slot_outcomes"]
    assert all(record.restaurant == "DORMITORY" for record in records)
    assert all(record.source_english == () for record in records)


def _dormitory_html(headers, rows):
    header = "".join(f"<th>{value}</th>" for value in headers)
    body = "".join(
        "<tr>" + "".join(f"<td>{value}</td>" for value in row) + "</tr>"
        for row in rows
    )
    return f'<table class="boxstyle02"><tr>{header}</tr>{body}</table>'


def test_dormitory_selects_requested_rows_after_the_seventh_row():
    rows = [
        [f"07-{day:02d}", f"중식-{day}", f"석식-{day}"]
        for day in range(24, 32)
    ] + [["08-01", "중식-1", "석식-1"], ["08-02", "중식-2", "석식-2"]]
    html = _dormitory_html(["날짜", "중식", "석식"], rows)

    records = parse_dormitory_html(html, ["20260801", "20260802"])

    assert [(record.date, record.source_slot, record.raw_text) for record in records] == [
        ("20260801", "중식", "중식-1"),
        ("20260801", "석식", "석식-1"),
        ("20260802", "중식", "중식-2"),
        ("20260802", "석식", "석식-2"),
    ]


def test_dormitory_summer_break_notice_closes_only_weekends_before_reopening():
    html = (FIXTURES / "dormitory_summer_break_week.html").read_text(encoding="utf-8")
    dates = [f"202608{day:02d}" for day in range(24, 31)]

    records = parse_dormitory_html(html, dates)

    closed = [record for record in records if record.date in {"20260829", "20260830"}]
    assert [record.date for record in closed] == ["20260829", "20260830"]
    assert all(record.source_slot == "전체" for record in closed)
    assert all(record.outcome == EXPECTED_EMPTY for record in closed)
    assert all(record.reason_code == "WEEKEND_CLOSED" for record in closed)
    assert all(record.raw_text == "" and record.source_english == () for record in closed)
    assert {record.date for record in records} == set(dates)
    assert all("주말 정상운영" not in record.raw_text for record in records)
    assert all(record.raw_text != "." for record in records)


def test_dormitory_reopening_date_and_later_weekends_use_normal_cells():
    html = (FIXTURES / "dormitory_summer_break_week.html").read_text(encoding="utf-8")

    records = parse_dormitory_html(html, ["20260905", "20260906"])

    assert [(record.source_slot, record.raw_text, record.outcome) for record in records] == [
        ("중식", "토요일 특식 쌀밥", SUCCESS),
        ("석식", "토요일 저녁 국", SUCCESS),
        ("중식", "일요일 특식 쌀밥", SUCCESS),
        ("석식", "일요일 저녁 국", SUCCESS),
    ]


@pytest.mark.parametrize(
    "page_notice",
    [
        "하계방학기간 주말에는 식당 운영을 하지 않습니다.",
        "9월5일 토요일 부터~ 주말 정상운영 합니다.",
    ],
)
def test_dormitory_weekend_policy_requires_closure_and_reopening_notices(page_notice):
    html = page_notice + _dormitory_html(
        ["날짜", "중식", "석식"], [["08-29 토", "비빔밥", "된장국"]]
    )

    records = parse_dormitory_html(html, ["20260829"])

    assert all(record.outcome == SUCCESS for record in records)


def test_dormitory_notice_and_punctuation_cells_are_not_menu_records():
    html = _dormitory_html(
        ["날짜", "중식", "석식"],
        [["08-29 토", "9월5일 토요일 부터~ 주말 정상운영 합니다.", "."]],
    )

    records = parse_dormitory_html(html, ["20260829"])

    assert all(record.outcome == AMBIGUOUS_EMPTY for record in records)
    assert all(record.reason_code == "EMPTY_CELL" for record in records)
    assert all(record.raw_text == "" for record in records)


def test_dormitory_holiday_range_notice_marks_each_closed_date_expected_empty():
    html = _dormitory_html(
        ["날짜", "조식", "중식", "석식"],
        [
            ["2026-09-21 (월)", "미운영", "제육볶음", "가츠동"],
            [
                "2026-09-24 (목)",
                "(추석연휴) 24일(목)~27일(일요일) 식당운영을 하지 않습니다.",
                ".",
                ".",
            ],
            ["2026-09-25 (금)", "", "", ""],
            ["2026-09-26 (토)", "", "", ""],
            ["2026-09-27 (일)", "", "", ""],
        ],
    )

    records = parse_dormitory_html(
        html,
        ["20260921", "20260924", "20260925", "20260926", "20260927"],
    )

    closed = [record for record in records if record.date != "20260921"]
    assert [record.date for record in closed] == [
        "20260924", "20260925", "20260926", "20260927"
    ]
    assert all(record.source_slot == "전체" for record in closed)
    assert all(record.outcome == EXPECTED_EMPTY for record in closed)
    assert all(record.reason_code == "HOLIDAY" for record in closed)


WINTER_NOTICE = (
    "*기숙사식당 배식시간 안내*\r\n*조식은 운영되지 않습니다.\r\n"
    "*주말,방학 운영시간\r\n중식 : 11시20분~13시30분 / 석식 : 17:00~18:20\r\n"
)
VACATION_HOURS = ["방학기간 운영시간", "", "중식 : 11:00~13:30", "석식 : 17:00~18:20"]
WEEKEND_NOTICE = ["동계방학기간", "주말에는", "식당 운영을", "하지 않습니다."]
LUNCH = ["얼큰김치찌개", "쌀밥", "제육불고기", "깍두기"]
DINNER = ["멸치칼국수", "쌀밥", "꼬마돈까스", "배추김치"]


def _real_dormitory_cell(lines):
    return "\r\n\t\t  " + "<br />\r\n".join(lines) + "\t\t  "


def _real_dormitory_html(rows, notice=WINTER_NOTICE):
    body = "".join(
        "<tr>\r\n<th>\r\n\t\t  "
        f"<a href=\"javascript:viewContent('{date}');\">{label}</a>\r\n\t\t  </th>\r\n"
        + "".join(
            f"<td>{_real_dormitory_cell(lines)}</td>\r\n"
            for lines in (breakfast, lunch, dinner, [])
        )
        + "</tr>\r\n"
        for date, label, breakfast, lunch, dinner in rows
    )
    return (
        f"<br>\t  {notice}\r\n"
        '<table class="boxstyle02"><thead><tr height=25>\r\n'
        '<th class="date">날짜</th><th class="mor">조식</th>'
        '<th class="lunch">중식</th><th class="lunch"> 석식 </th>'
        '<th class="dinner">중.석식</th></tr></thead>\r\n'
        f"<tbody>{body}</tbody></table>"
    )


def _row(date, breakfast, lunch, dinner):
    weekday = "월화수목금토일"[datetime.strptime(date, "%Y-%m-%d").weekday()]
    return (date, f"{date} ({weekday})", breakfast, lunch, dinner)


def _outcomes(records):
    return [
        (record.date, record.source_slot, record.outcome, record.reason_code)
        for record in records
    ]


def test_dormitory_winter_week_with_christmas_notices():
    html = _real_dormitory_html(
        [
            _row("2026-12-21", VACATION_HOURS, LUNCH, DINNER),
            _row("2026-12-22", ["미운영"], LUNCH, DINNER),
            _row("2026-12-24", ["미운영"], LUNCH, ["24일(화요일)", "석식은 운영하지", "않습니다.", ""]),
            _row("2026-12-25", ["25일 (성탄절)", "크리스마스는", "식당 운영을", "하지 않습니다.", "", ""], ["."], ["."]),
            _row("2026-12-26", WEEKEND_NOTICE, ["."], ["."]),
            _row("2026-12-27", [""], [""], [""]),
        ]
    )
    dates = ["20261221", "20261222", "20261224", "20261225", "20261226", "20261227"]

    records = parse_dormitory_html(html, dates)

    assert _outcomes(records) == [
        ("20261221", "중식", SUCCESS, "SOURCE_AVAILABLE"),
        ("20261221", "석식", SUCCESS, "SOURCE_AVAILABLE"),
        ("20261222", "중식", SUCCESS, "SOURCE_AVAILABLE"),
        ("20261222", "석식", SUCCESS, "SOURCE_AVAILABLE"),
        ("20261224", "중식", SUCCESS, "SOURCE_AVAILABLE"),
        ("20261224", "석식", EXPECTED_EMPTY, "CLOSED_MARKER"),
        ("20261225", "전체", EXPECTED_EMPTY, "HOLIDAY"),
        ("20261226", "전체", EXPECTED_EMPTY, "WEEKEND_CLOSED"),
        ("20261227", "전체", EXPECTED_EMPTY, "WEEKEND_CLOSED"),
    ]
    assert records[0].raw_text == " ".join(LUNCH)
    assert records[1].raw_text == " ".join(DINNER)


def test_dormitory_new_year_week_greeting_is_not_a_menu():
    html = _real_dormitory_html(
        [
            _row("2026-12-28", VACATION_HOURS, LUNCH, DINNER),
            _row("2026-12-31", ["미운영"], LUNCH, ["31일(목요일)", "석식은 운영하지", "않습니다.", ""]),
            _row("2027-01-01", ["1월1일 (신정)에는", "식당 운영을", "하지 않습니다.", ""], ["새해 ", "福(복)", "많이 받으세요.", ""], ["."]),
            _row("2027-01-02", WEEKEND_NOTICE + ["", ""], ["."], ["."]),
            _row("2027-01-03", [""], [""], [""]),
        ]
    )
    dates = ["20261228", "20261231", "20270101", "20270102", "20270103"]

    records = parse_dormitory_html(html, dates)

    assert _outcomes(records) == [
        ("20261228", "중식", SUCCESS, "SOURCE_AVAILABLE"),
        ("20261228", "석식", SUCCESS, "SOURCE_AVAILABLE"),
        ("20261231", "중식", SUCCESS, "SOURCE_AVAILABLE"),
        ("20261231", "석식", EXPECTED_EMPTY, "CLOSED_MARKER"),
        ("20270101", "전체", EXPECTED_EMPTY, "HOLIDAY"),
        ("20270102", "전체", EXPECTED_EMPTY, "WEEKEND_CLOSED"),
        ("20270103", "전체", EXPECTED_EMPTY, "WEEKEND_CLOSED"),
    ]
    assert all("받으세요" not in record.raw_text for record in records)


def test_dormitory_empty_weekday_stays_ambiguous_during_weekend_closure():
    html = _real_dormitory_html(
        [
            _row("2026-12-26", WEEKEND_NOTICE, ["."], ["."]),
            _row("2026-12-28", ["미운영"], [""], ["."]),
        ]
    )

    records = parse_dormitory_html(html, ["20261226", "20261228"])

    assert _outcomes(records) == [
        ("20261226", "전체", EXPECTED_EMPTY, "WEEKEND_CLOSED"),
        ("20261228", "중식", AMBIGUOUS_EMPTY, "EMPTY_CELL"),
        ("20261228", "석식", AMBIGUOUS_EMPTY, "EMPTY_CELL"),
    ]


def test_dormitory_weekend_with_menus_stays_menu_during_weekend_closure():
    html = _real_dormitory_html([_row("2027-01-09", [""], LUNCH, DINNER)])

    records = parse_dormitory_html(html, ["20270109"])

    assert _outcomes(records) == [
        ("20270109", "중식", SUCCESS, "SOURCE_AVAILABLE"),
        ("20270109", "석식", SUCCESS, "SOURCE_AVAILABLE"),
    ]


def test_dormitory_empty_weekend_without_closure_notice_stays_ambiguous():
    html = _real_dormitory_html([_row("2027-01-03", [""], [""], [""])], notice="")

    records = parse_dormitory_html(html, ["20270103"])

    assert [record.outcome for record in records] == [AMBIGUOUS_EMPTY, AMBIGUOUS_EMPTY]


def test_soongguri_holiday_and_slot_empty_outcomes_are_explicit():
    with pytest.raises(HolidayError) as raised:
        parse_soongguri_html("<main>오늘은 쉽니다.</main>", "20260713", "DODAM")
    assert raised.value.outcome == EXPECTED_EMPTY
    assert raised.value.reason_code == "HOLIDAY"

    records = parse_soongguri_html(
        "<table>"
        '<tr><td class="menu_nm">중식1</td><td>미운영</td></tr>'
        '<tr><td class="menu_nm">석식1</td><td>비빔밥</td></tr>'
        "</table>",
        "20260713",
        "DODAM",
    )
    assert records[0].outcome == EXPECTED_EMPTY
    assert records[0].reason_code == "CLOSED_MARKER"
    assert records[1].outcome == SUCCESS


@pytest.mark.parametrize(
    "notice",
    ["대체공휴일 로 휴무 입니다.", "한글날 로 휴무 입니다."],
)
def test_soongguri_sentence_style_closure_notice_is_expected_empty(notice):
    records = parse_soongguri_html(
        "<table>"
        f'<tr><td class="menu_nm">중식1</td><td>{notice}</td></tr>'
        "</table>",
        "20261009",
        "DODAM",
    )

    assert records[0].outcome == EXPECTED_EMPTY
    assert records[0].reason_code == "CLOSED_MARKER"


@pytest.mark.parametrize(
    "notice",
    [
        "개교기념일 행사 로 웰빙 코너 운영하지 않습니다.",
        "개교기념일 행사 로 웰빙 코너 운영하지 않음",
    ],
)
def test_soongguri_operating_denial_sentence_is_expected_empty(notice):
    records = parse_soongguri_html(
        "<table>"
        f'<tr><td class="menu_nm">중식4</td><td>{notice}</td></tr>'
        "</table>",
        "20261010",
        "DODAM",
    )

    assert records[0].outcome == EXPECTED_EMPTY
    assert records[0].reason_code == "CLOSED_MARKER"


def test_soongguri_saturday_vacation_notice_is_expected_empty():
    notice = "방학 기간에는 토요일 운영을 하지 않습니다. 건강하고 보람찬 방학 보내세요!"
    records = parse_soongguri_html(
        "<table>"
        f'<tr><td class="menu_nm">중식1</td><td>{notice}</td></tr>'
        "</table>",
        "20270102",
        "DODAM",
    )

    assert records[0].outcome == EXPECTED_EMPTY
    assert records[0].reason_code == "CLOSED_MARKER"


@pytest.mark.parametrize(
    "menu",
    [
        "Serve Kitchen [대면코너] ❥･• 소고기버섯불고기 ❥･• 빨간두부조림 "
        "소고기버섯불고기, 빨간두부조림 - 6.5 ( Beef and Mushroom Bulgogi )",
        "⚝ 소고기샤브쌀국수 ⚝ Beef Shabu Pho - 6.5 ( Beef Shabu Pho )",
    ],
)
def test_soongguri_priced_menu_with_new_decorations_is_success(menu):
    second = "⚝ 돈육김치찌개 ⚝ 쌀밥 - 6.0 ( Pork Kimchi Stew )"
    records = parse_soongguri_html(
        "<table>"
        f'<tr><td class="menu_nm">중식1</td><td>{menu}</td></tr>'
        f'<tr><td class="menu_nm">중식4</td><td>{second}</td></tr>'
        "</table>",
        "20270104",
        "DODAM",
    )

    assert [record.outcome for record in records] == [SUCCESS, SUCCESS]
    assert has_price_marker(menu) and has_price_marker(second)


@pytest.mark.parametrize(
    "text",
    [
        "방학 기간에는 토요일 운영을 하지 않습니다.",
        "중식1 즐거운 성탄절 되세요~",
        "중식 : 11:00~13:30",
        "2026-12-25 (금)",
    ],
)
def test_has_price_marker_ignores_notices_hours_and_dates(text):
    assert has_price_marker(text) is False


def test_soongguri_menu_with_embedded_closure_words_remains_success():
    records = parse_soongguri_html(
        "<table>"
        '<tr><td class="menu_nm">중식1</td>'
        "<td>★ 휴무없는 제육볶음 - 5.0</td></tr>"
        "</table>",
        "20261009",
        "DODAM",
    )

    assert records[0].outcome == SUCCESS


def test_soongguri_long_closure_notice_without_price_is_expected_empty():
    notice = (
        "중식4 [공지] 10월 8일(목) 웰빙코너 휴무 안내 "
        "개교 129주년 기념행사로 인해 아래와 같이 웰빙코너 운영을 중단합니다."
    )
    records = parse_soongguri_html(
        "<table>"
        f'<tr><td class="menu_nm">중식4</td><td>{notice}</td></tr>'
        "</table>",
        "20261008",
        "DODAM",
    )

    assert records[0].outcome == EXPECTED_EMPTY
    assert records[0].reason_code == "CLOSED_MARKER"


def test_soongguri_empty_and_malformed_sources_fail_deterministically():
    with pytest.raises(SourceParseError) as empty:
        parse_soongguri_html("", "20260713", "HAKSIK")
    assert empty.value.reason_code == "SOURCE_EMPTY"
    assert empty.value.outcome == AMBIGUOUS_EMPTY

    with pytest.raises(SourceParseError) as malformed:
        parse_soongguri_html("<section>renamed menu</section>", "20260713", "HAKSIK")
    assert malformed.value.reason_code == "SOURCE_SCHEMA_CHANGED"

    with pytest.raises(SourceParseError) as missing_cell:
        parse_soongguri_html(
            '<table><tr><td class="menu_nm">중식1</td></tr></table>',
            "20260713",
            "HAKSIK",
        )
    assert missing_cell.value.reason_code == "SOURCE_EMPTY"


def test_dormitory_missing_header_cell_and_malformed_rowspan_are_explicit():
    with pytest.raises(SourceParseError) as missing_header:
        parse_dormitory_html(
            _dormitory_html(["요일", "중식", "석식"], [["월", "밥", "국"]]),
            ["20260713"],
        )
    assert missing_header.value.reason_code == "MISSING_DATE_HEADER"

    records = parse_dormitory_html(
        _dormitory_html(["날짜", "중식", "석식"], [["07-13", "비빔밥"]]),
        ["20260713"],
    )
    assert records[1].source_slot == "석식"
    assert records[1].outcome == AMBIGUOUS_EMPTY
    assert records[1].reason_code == "MISSING_SLOT_COLUMN"

    malformed_span = (
        '<table class="boxstyle02">'
        "<tr><th>날짜</th><th>중식</th><th>석식</th></tr>"
        '<tr><td rowspan="3">07-13</td><td>비빔밥</td><td>카레</td></tr>'
        "</table>"
    )
    with pytest.raises(SourceParseError) as malformed:
        parse_dormitory_html(malformed_span, ["20260713"])
    assert malformed.value.reason_code == "SOURCE_SCHEMA_CHANGED"


class _Response:
    def __init__(self, html="", error=None, body=None, charset=None, status=200):
        self.html = html
        self.error = error
        self.body = body
        self.charset = charset
        self.status = status

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc, traceback):
        return False

    def raise_for_status(self):
        if self.error is not None:
            raise self.error

    async def text(self):
        return self.html

    async def read(self):
        return self.body if self.body is not None else self.html.encode("utf-8")


class _Session:
    def __init__(self, response):
        self.response = response
        self.calls = []

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc, traceback):
        return False

    def get(self, *args, **kwargs):
        self.calls.append((args, kwargs))
        return self.response


@pytest.mark.asyncio
async def test_fetch_meals_preserves_source_url_and_date_formats():
    dodam_html = (FIXTURES / "dodam.html").read_text(encoding="utf-8")
    soongguri_session = _Session(_Response(dodam_html))

    records = await fetch_meals(
        "DODAM",
        "20260713",
        session_factory=lambda: soongguri_session,
        soongguri_base_url="https://source.example/menu",
    )

    assert records[0].restaurant == "DODAM"
    assert soongguri_session.calls == [
        (("https://source.example/menu?rcd=2&sdt=20260713",), {})
    ]

    dorm_html = (FIXTURES / "dormitory.html").read_text(encoding="utf-8")
    dormitory_session = _Session(_Response(dorm_html))
    await fetch_meals(
        "DORMITORY",
        "20260713",
        requested_dates=["20260713", "20260714"],
        session_factory=lambda: dormitory_session,
        dormitory_base_url="https://source.example/dormitory",
    )
    assert dormitory_session.calls == [
        (
            ("https://source.example/dormitory",),
            {
                "params": {
                    "viewform": "B0001_foodboard_list",
                    "gyear": 2026,
                    "gmonth": 7,
                    "gday": 13,
                }
            },
        )
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize("requested", ["20260719", "20260716"])
async def test_dormitory_requests_week_monday_for_any_weekday(requested):
    dorm_html = (FIXTURES / "dormitory.html").read_text(encoding="utf-8")
    session = _Session(_Response(dorm_html))

    await fetch_meals(
        "DORMITORY",
        requested,
        requested_dates=[requested],
        session_factory=lambda: session,
        dormitory_base_url="https://source.example/dormitory",
    )

    assert session.calls[0][1]["params"] == {
        "viewform": "B0001_foodboard_list",
        "gyear": 2026,
        "gmonth": 7,
        "gday": 13,
    }


@pytest.mark.asyncio
async def test_fetch_failure_uses_one_attempt_and_preserves_error_classification():
    failure = TimeoutError("provider detail")
    session = _Session(_Response(error=failure))

    with pytest.raises(ScraperError) as raised:
        await fetch_meals(
            "FACULTY",
            "20260713",
            session_factory=lambda: session,
            soongguri_base_url="https://source.example/menu",
        )

    assert len(session.calls) == 1
    assert raised.value.reason_code == "SOURCE_HTTP_ERROR"
    assert raised.value.outcome == API_FAILURE
    assert raised.value.error_type == "TimeoutError"
    assert raised.value.__cause__ is None
    assert "provider detail" not in str(raised.value)


MAINTENANCE_PAGE = (
    "<html><head><title>솔루션의 강국 - 월드베스트</title></head>"
    "<body><img src='/images/error/not-found.gif'>현재 업데이트 준비중입니다</body></html>"
)


@pytest.mark.asyncio
async def test_dormitory_sunday_requests_previous_monday():
    dorm_html = (FIXTURES / "dormitory.html").read_text(encoding="utf-8")
    session = _Session(_Response(dorm_html))

    await fetch_meals(
        "DORMITORY",
        "20261101",
        requested_dates=["20261101"],
        session_factory=lambda: session,
        dormitory_base_url="https://source.example/dormitory",
    )

    params = session.calls[0][1]["params"]
    assert (params["gyear"], params["gmonth"], params["gday"]) == (2026, 10, 26)


@pytest.mark.asyncio
async def test_dormitory_relay_url_and_token_header(monkeypatch):
    monkeypatch.setenv("DORMITORY_RELAY_URL", "https://relay.example/dorm")
    monkeypatch.setenv("DORMITORY_RELAY_TOKEN", "relay-token")
    expected = SOURCE["DORMITORY"]
    dorm_html = (FIXTURES / "dormitory.html").read_text(encoding="utf-8")
    session = _Session(_Response(body=dorm_html.encode("cp949"), charset=None))

    records = await fetch_meals(
        "DORMITORY",
        expected["dates"][0],
        requested_dates=expected["dates"],
        session_factory=lambda: session,
    )

    (args, kwargs), = session.calls
    assert args == ("https://relay.example/dorm",)
    assert kwargs["headers"] == {"X-Relay-Token": "relay-token"}
    assert set(kwargs["params"]) == {"gyear", "gmonth", "gday"}
    assert records == parse_dormitory_html(dorm_html, expected["dates"])


def test_dormitory_maintenance_page_is_source_blocked():
    with pytest.raises(SourceParseError) as raised:
        parse_dormitory_html(MAINTENANCE_PAGE, ["20261102"])
    assert raised.value.reason_code == "SOURCE_BLOCKED"
    assert raised.value.outcome == AMBIGUOUS_EMPTY


@pytest.mark.asyncio
async def test_parse_failure_logs_status_length_and_title_without_body(caplog):
    session = _Session(_Response(MAINTENANCE_PAGE))

    with pytest.raises(SourceParseError):
        await fetch_meals(
            "DORMITORY",
            "20261102",
            session_factory=lambda: session,
            dormitory_base_url="https://source.example/dormitory",
        )

    logged = caplog.text
    assert "SOURCE_BLOCKED" in logged
    assert "status=200" in logged
    assert "솔루션의 강국" in logged
    assert "업데이트 준비중" not in logged
