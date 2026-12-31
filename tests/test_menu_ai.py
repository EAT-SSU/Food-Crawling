import json
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from tenacity import wait_none

from functions import menu_ai


def _response(arguments, *, name=menu_ai.TOOL_NAME, call_count=1):
    calls = [
        SimpleNamespace(
            function=SimpleNamespace(
                name=name,
                arguments=(
                    arguments
                    if isinstance(arguments, str)
                    else json.dumps(arguments, ensure_ascii=False)
                ),
            )
        )
        for _ in range(call_count)
    ]
    return SimpleNamespace(
        choices=[SimpleNamespace(message=SimpleNamespace(tool_calls=calls))]
    )


def _valid_dormitory():
    return {
        "isMenu": True,
        "menuNames": ["김치찌개", "쌀밥", "계란말이"],
        "mainCandidates": [
            {"menuIndex": 0, "nameEn": "Kimchi Stew"},
            {"menuIndex": 1, "nameEn": "Rice"},
            {"menuIndex": 2, "nameEn": "Rolled Omelette"},
        ],
    }


def test_tool_schema_is_strict_and_index_based():
    function_schema = cast(dict[str, Any], cast(object, menu_ai.MENU_TOOL["function"]))
    assert menu_ai.MODEL_ID == "gpt-5.6-luna"
    assert function_schema["name"] == "extract_main_menus"
    assert function_schema["strict"] is True
    parameters = function_schema["parameters"]
    assert parameters["additionalProperties"] is False
    assert parameters["required"] == ["isMenu", "menuNames", "mainCandidates"]
    assert parameters["properties"]["isMenu"] == {"type": "boolean"}
    assert "minItems" not in parameters["properties"]["menuNames"]
    assert "uniqueItems" not in parameters["properties"]["menuNames"]
    candidate = parameters["properties"]["mainCandidates"]["items"]
    assert candidate["additionalProperties"] is False
    assert candidate["required"] == ["menuIndex", "nameEn"]


def test_dormitory_assembles_name_ko_directly_from_menu_index():
    arguments = _valid_dormitory()
    result = menu_ai.parse_tool_response(
        _response(arguments), "DORMITORY", "김치찌개 쌀밥 계란말이"
    )

    assert result == {
        "isMenu": True,
        "menuNames": ["김치찌개", "쌀밥", "계란말이"],
        "mainMenus": [
            {"nameKo": "김치찌개", "nameEn": "Kimchi Stew"},
            {"nameKo": "쌀밥", "nameEn": "Rice"},
            {"nameKo": "계란말이", "nameEn": "Rolled Omelette"},
        ],
    }
    assert result["mainMenus"][1]["nameKo"] is result["menuNames"][1]


def test_duplicate_live_dodam_menu_text_is_rejected():
    arguments = {
        "isMenu": True,
        "menuNames": ["생고기제육볶음", "생고기제육볶음"],
        "mainCandidates": [
            {"menuIndex": 0, "nameEn": "Stir-fried Pork"},
            {"menuIndex": 1, "nameEn": "Stir-fried Pork"},
        ],
    }

    with pytest.raises(menu_ai.MenuInterpretationError, match="duplicates"):
        menu_ai.validate_tool_arguments(
            arguments,
            "DODAM",
            "생고기제육볶음 Stir-fried Pork",
            ["Stir-fried Pork"],
        )


@pytest.mark.parametrize(
    ("contamination", "error"),
    [
        ("중식1", "meal-slot"),
        ("석식1", "meal-slot"),
        ("조식1", "meal-slot"),
        ("Serve Kitchen", "Hangul"),
        ("[대면코너]", "bracketed"),
        ("★", "Hangul"),
    ],
)
def test_live_dodam_non_food_menu_names_are_rejected(contamination, error):
    arguments = {
        "isMenu": True,
        "menuNames": [contamination],
        "mainCandidates": [{"menuIndex": 0, "nameEn": "Spicy Pork"}],
    }

    with pytest.raises(menu_ai.MenuInterpretationError, match=error):
        menu_ai.validate_tool_arguments(
            arguments, "DODAM", f"{contamination} Spicy Pork"
        )


def test_korean_dish_names_may_contain_digits_parentheses_ampersands_and_spaces():
    menu_names = ["제육볶음 2인분", "돈까스(매운맛)", "김치 & 참치 볶음밥"]
    arguments = {
        "isMenu": True,
        "menuNames": menu_names,
        "mainCandidates": [
            {"menuIndex": 0, "nameEn": "Pork for Two"},
            {"menuIndex": 1, "nameEn": "Spicy Pork Cutlet"},
            {"menuIndex": 2, "nameEn": "Kimchi and Tuna Fried Rice"},
        ],
    }

    result = menu_ai.validate_tool_arguments(
        arguments, "DORMITORY", " ".join(menu_names)
    )

    assert result["menuNames"] == menu_names
    assert [item["nameKo"] for item in result["mainMenus"]] == menu_names


@pytest.mark.parametrize("restaurant", ["HAKSIK", "DODAM", "FACULTY"])
def test_site_restaurants_accept_only_verbatim_source_english(restaurant):
    arguments = {
        "isMenu": True,
        "menuNames": ["제육볶음"],
        "mainCandidates": [{"menuIndex": 0, "nameEn": "Spicy Pork"}],
    }

    from_raw = menu_ai.validate_tool_arguments(
        arguments, restaurant, "중식1 제육볶음 Spicy Pork 쌀밥"
    )
    from_evidence = menu_ai.validate_tool_arguments(
        arguments, restaurant, "중식1 제육볶음", ["Spicy Pork"]
    )

    assert from_raw["mainMenus"] == [
        {"nameKo": "제육볶음", "nameEn": "Spicy Pork"}
    ]
    assert from_evidence == from_raw


def test_site_restaurant_rejects_generated_or_altered_english():
    arguments = {
        "isMenu": True,
        "menuNames": ["제육볶음"],
        "mainCandidates": [{"menuIndex": 0, "nameEn": "Spicy Pork Dish"}],
    }

    with pytest.raises(menu_ai.MenuInterpretationError, match="verbatim"):
        menu_ai.validate_tool_arguments(
            arguments, "DODAM", "제육볶음 Spicy Pork", ["Spicy Pork"]
        )


@pytest.mark.parametrize(
    ("menu_names", "candidates"),
    [
        (["카레라이스"], [{"menuIndex": 0, "nameEn": "Curry Rice"}]),
        (
            ["카레라이스", "단무지"],
            [
                {"menuIndex": 0, "nameEn": "Curry Rice"},
                {"menuIndex": 1, "nameEn": "Pickled Radish"},
            ],
        ),
    ],
)
def test_dormitory_requires_all_candidates_when_fewer_than_three(
    menu_names, candidates
):
    result = menu_ai.validate_tool_arguments(
        {"isMenu": True, "menuNames": menu_names, "mainCandidates": candidates},
        "DORMITORY",
        "원본에는 영어가 없어도 됨",
    )

    assert len(result["mainMenus"]) == len(menu_names)


@pytest.mark.parametrize(
    "arguments",
    [
        [],
        {"isMenu": True, "menuNames": ["밥"], "mainCandidates": [], "extra": 1},
        {"isMenu": True, "mainCandidates": []},
        {"isMenu": True, "menuNames": ["밥"]},
        {"isMenu": True, "menuNames": [], "mainCandidates": []},
        {"isMenu": True, "menuNames": [1], "mainCandidates": []},
        {"isMenu": True, "menuNames": [" "], "mainCandidates": []},
        {"isMenu": True, "menuNames": ["밥"], "mainCandidates": "bad"},
        {"isMenu": True, "menuNames": ["밥"], "mainCandidates": ["bad"]},
        {
            "isMenu": True,
            "menuNames": ["밥"],
            "mainCandidates": [{"menuIndex": 0, "nameEn": "Rice", "extra": 1}],
        },
        {
            "isMenu": True,
            "menuNames": ["밥"],
            "mainCandidates": [{"menuIndex": 0}],
        },
        {
            "isMenu": True,
            "menuNames": ["밥"],
            "mainCandidates": [{"nameEn": "Rice"}],
        },
        {
            "isMenu": True,
            "menuNames": ["밥"],
            "mainCandidates": [{"menuIndex": -1, "nameEn": "Rice"}],
        },
        {
            "isMenu": True,
            "menuNames": ["밥"],
            "mainCandidates": [{"menuIndex": 1, "nameEn": "Rice"}],
        },
        {
            "isMenu": True,
            "menuNames": ["밥"],
            "mainCandidates": [{"menuIndex": True, "nameEn": "Rice"}],
        },
        {
            "isMenu": True,
            "menuNames": ["밥"],
            "mainCandidates": [{"menuIndex": 0.0, "nameEn": "Rice"}],
        },
        {
            "isMenu": True,
            "menuNames": ["밥"],
            "mainCandidates": [{"menuIndex": 0, "nameEn": " "}],
        },
        {
            "isMenu": True,
            "menuNames": ["밥"],
            "mainCandidates": [{"menuIndex": 0, "nameEn": "쌀밥"}],
        },
        {
            "isMenu": True,
            "menuNames": ["밥"],
            "mainCandidates": [{"menuIndex": 0, "nameEn": "123"}],
        },
        {
            "isMenu": True,
            "menuNames": ["밥", "국"],
            "mainCandidates": [
                {"menuIndex": 0, "nameEn": "Rice"},
                {"menuIndex": 0, "nameEn": "Rice"},
            ],
        },
    ],
)
def test_malformed_argument_shapes_fail_deterministically(arguments):
    with pytest.raises(menu_ai.MenuInterpretationError):
        menu_ai.validate_tool_arguments(arguments, "DORMITORY", "밥 국")


@pytest.mark.parametrize(
    "arguments",
    [
        {"isMenu": True, "menuNames": ["밥"], "mainCandidates": []},
        {
            "isMenu": True,
            "menuNames": ["밥", "국", "김치", "계란"],
            "mainCandidates": [
                {"menuIndex": 0, "nameEn": "Rice"},
                {"menuIndex": 1, "nameEn": "Soup"},
            ],
        },
        {
            "isMenu": True,
            "menuNames": ["밥", "국", "김치"],
            "mainCandidates": [
                {"menuIndex": 0, "nameEn": "Rice"},
                {"menuIndex": 1, "nameEn": "Soup"},
                {"menuIndex": 2, "nameEn": "Kimchi"},
                {"menuIndex": 0, "nameEn": "Rice"},
            ],
        },
    ],
)
def test_dormitory_candidate_count_policy_is_strict(arguments):
    with pytest.raises(menu_ai.MenuInterpretationError):
        menu_ai.validate_tool_arguments(arguments, "DORMITORY", "밥 국 김치 계란")


def test_site_restaurants_require_at_least_one_candidate():
    with pytest.raises(menu_ai.MenuInterpretationError, match="at least one"):
        menu_ai.validate_tool_arguments(
            {"isMenu": True, "menuNames": ["밥"], "mainCandidates": []},
            "HAKSIK",
            "밥 Rice",
        )


@pytest.mark.parametrize(
    "response",
    [
        SimpleNamespace(choices=[]),
        SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(tool_calls=[]))]),
        _response({}, name="wrong_tool"),
        _response({}, call_count=2),
        _response("{"),
        SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace())]),
    ],
)
def test_invalid_tool_envelopes_are_rejected(response):
    with pytest.raises(menu_ai.MenuInterpretationError):
        menu_ai.parse_tool_response(response, "DORMITORY", "밥")


@pytest.mark.asyncio
async def test_interpret_menu_uses_exact_model_tool_and_choice():
    completion = AsyncMock(return_value=_response(_valid_dormitory()))
    client = MagicMock()
    client.chat.completions.create = completion

    with patch("functions.menu_ai.AsyncOpenAI", return_value=client) as constructor:
        result = await menu_ai.interpret_menu(
            "secret", "DORMITORY", "김치찌개 쌀밥 계란말이"
        )

    constructor.assert_called_once_with(api_key="secret")
    assert completion.await_args is not None
    kwargs = completion.await_args.kwargs
    assert kwargs["model"] == "gpt-5.6-luna"
    assert kwargs["tools"] == [menu_ai.MENU_TOOL]
    assert kwargs["tool_choice"] == {
        "type": "function",
        "function": {"name": menu_ai.TOOL_NAME},
    }
    assert kwargs["reasoning_effort"] == "none"
    assert result["mainMenus"][1] == {"nameKo": "쌀밥", "nameEn": "Rice"}


@pytest.mark.asyncio
async def test_transient_provider_failure_retries_three_times_without_test_sleep():
    completion = AsyncMock(side_effect=RuntimeError("transient"))
    client = MagicMock()
    client.chat.completions.create = completion
    request_and_parse = cast(Any, menu_ai._request_and_parse)
    original_wait = request_and_parse.retry.wait
    request_and_parse.retry.wait = wait_none()
    try:
        with patch("functions.menu_ai.AsyncOpenAI", return_value=client):
            with pytest.raises(RuntimeError, match="transient"):
                await menu_ai.interpret_menu("secret", "DORMITORY", "밥")
    finally:
        request_and_parse.retry.wait = original_wait

    assert completion.await_count == 3
    assert request_and_parse.retry.stop.max_attempt_number == 3
    assert original_wait.wait_fixed == 5


@pytest.mark.asyncio
async def test_malformed_completion_retries_fresh_completions_three_times():
    completion = AsyncMock(
        side_effect=[_response("{"), _response("{"), _response(_valid_dormitory())]
    )
    client = MagicMock()
    client.chat.completions.create = completion
    request_and_parse = cast(Any, menu_ai._request_and_parse)
    original_wait = request_and_parse.retry.wait
    request_and_parse.retry.wait = wait_none()
    try:
        with patch("functions.menu_ai.AsyncOpenAI", return_value=client):
            result = await menu_ai.interpret_menu(
                "secret", "DORMITORY", "김치찌개 쌀밥 계란말이"
            )
    finally:
        request_and_parse.retry.wait = original_wait

    assert completion.await_count == 3
    assert result["menuNames"] == ["김치찌개", "쌀밥", "계란말이"]


@pytest.mark.asyncio
async def test_exhausted_provider_retry_is_not_multiplied_by_validation_retry():
    completion = AsyncMock(side_effect=RuntimeError("provider secret"))
    client = MagicMock()
    client.chat.completions.create = completion
    request_and_parse = cast(Any, menu_ai._request_and_parse)
    original_wait = request_and_parse.retry.wait
    request_and_parse.retry.wait = wait_none()
    try:
        with patch("functions.menu_ai.AsyncOpenAI", return_value=client):
            with pytest.raises(RuntimeError, match="provider secret"):
                await menu_ai.interpret_menu("secret", "DORMITORY", "밥")
    finally:
        request_and_parse.retry.wait = original_wait

    assert completion.await_count == 3


@pytest.mark.asyncio
async def test_transport_and_validation_failures_share_one_three_call_budget():
    completion = AsyncMock(
        side_effect=[RuntimeError("transient"), _response("{"), _response(_valid_dormitory())]
    )
    client = MagicMock()
    client.chat.completions.create = completion
    request_and_parse = cast(Any, menu_ai._request_and_parse)
    original_wait = request_and_parse.retry.wait
    request_and_parse.retry.wait = wait_none()
    try:
        with patch("functions.menu_ai.AsyncOpenAI", return_value=client):
            result = await menu_ai.interpret_menu(
                "secret", "DORMITORY", "김치찌개 쌀밥 계란말이"
            )
    finally:
        request_and_parse.retry.wait = original_wait

    assert completion.await_count == 3
    assert result["menuNames"] == ["김치찌개", "쌀밥", "계란말이"]


@pytest.mark.parametrize(
    ("call", "expected_reason"),
    [
        (
            lambda: menu_ai.validate_tool_arguments([], "DORMITORY", "밥"),
            "INVALID_TOOL_ARGUMENTS",
        ),
        (
            lambda: menu_ai.validate_tool_arguments(
                {"isMenu": True, "menuNames": ["밥", "밥"], "mainCandidates": []},
                "DORMITORY",
                "밥",
            ),
            "DUPLICATE_MENU_NAMES",
        ),
        (
            lambda: menu_ai.parse_tool_response(_response("{"), "DORMITORY", "밥"),
            "INVALID_TOOL_ARGUMENTS_JSON",
        ),
        (
            lambda: menu_ai.parse_tool_response(
                _response({}, name="https://provider.invalid/secret"),
                "DORMITORY",
                "밥",
            ),
            "UNEXPECTED_TOOL_NAME",
        ),
        (
            lambda: menu_ai.validate_tool_arguments(
                {
                    "isMenu": True,
                    "menuNames": ["밥"],
                    "mainCandidates": [{"menuIndex": 0, "nameEn": "쌀밥"}],
                },
                "DORMITORY",
                "밥",
            ),
            "NON_ENGLISH_NAME_EN",
        ),
    ],
)
def test_validation_errors_expose_allowlisted_reason_codes(call, expected_reason):
    with pytest.raises(menu_ai.MenuInterpretationError) as raised:
        call()

    assert raised.value.reason_code == expected_reason
    assert raised.value.reason_code in menu_ai.MENU_INTERPRETATION_REASON_CODES


def test_unknown_reason_code_collapses_to_generic_allowlisted_reason():
    error = menu_ai.MenuInterpretationError("untrusted detail", "PROVIDER_SECRET")

    assert error.reason_code == "VALIDATION_FAILED"


@pytest.mark.asyncio
async def test_interpret_menu_closes_client():
    client = MagicMock()
    client.chat.completions.create = AsyncMock(return_value=_response(_valid_dormitory()))

    with patch("functions.menu_ai.AsyncOpenAI", return_value=client):
        await menu_ai.interpret_menu("secret", "DORMITORY", "김치찌개 쌀밥 계란말이")

    client.__aexit__.assert_awaited_once()


@pytest.mark.parametrize(
    ("restaurant", "raw_source"),
    [
        ("DODAM", "중식1 즐거운 성탄절 되세요~"),
        ("DORMITORY", "24일(화요일) 석식은 운영하지 않습니다."),
        ("DORMITORY", "새해 福(복) 많이 받으세요."),
    ],
)
def test_notice_returns_empty_interpretation(restaurant, raw_source):
    result = menu_ai.parse_tool_response(
        _response({"isMenu": False, "menuNames": [], "mainCandidates": []}),
        restaurant,
        raw_source,
    )

    assert result == {"isMenu": False, "menuNames": [], "mainMenus": []}


@pytest.mark.parametrize(
    "arguments",
    [
        {"isMenu": False, "menuNames": ["운영하지 않습니다"], "mainCandidates": []},
        {
            "isMenu": False,
            "menuNames": [],
            "mainCandidates": [{"menuIndex": 0, "nameEn": "Closed"}],
        },
    ],
)
def test_notice_with_menu_content_is_rejected(arguments):
    with pytest.raises(menu_ai.MenuInterpretationError) as raised:
        menu_ai.validate_tool_arguments(arguments, "DORMITORY", "석식은 운영하지 않습니다.")

    assert raised.value.reason_code == "INVALID_NOTICE"


@pytest.mark.parametrize(
    "raw_source",
    [
        "중식1 Serve Kitchen [대면코너] ❥･• 소고기버섯불고기 ❥･• 빨간두부조림 - 6.5 ( Beef )",
        "중식4 ⚝ 소고기샤브쌀국수 ⚝ Beef Shabu Pho - 6.5 (",
    ],
)
def test_notice_on_priced_source_is_rejected(raw_source):
    with pytest.raises(menu_ai.MenuInterpretationError) as raised:
        menu_ai.validate_tool_arguments(
            {"isMenu": False, "menuNames": [], "mainCandidates": []}, "DODAM", raw_source
        )

    assert raised.value.reason_code == "NOTICE_WITH_PRICE"


@pytest.mark.parametrize(
    ("menu_name", "name_en"),
    [
        ("운영하지 않습니다", "Not in operation"),
        ("새해 복 많이 받으세요.", "Happy New Year"),
        ("즐거운 성탄절 되세요~", "Merry Christmas"),
        ("식당 운영을 하지 않습니다", "Closed"),
    ],
)
def test_menu_names_that_are_notices_are_rejected(menu_name, name_en):
    arguments = {
        "isMenu": True,
        "menuNames": [menu_name],
        "mainCandidates": [{"menuIndex": 0, "nameEn": name_en}],
    }

    with pytest.raises(menu_ai.MenuInterpretationError) as raised:
        menu_ai.validate_tool_arguments(arguments, "DORMITORY", menu_name)

    assert raised.value.reason_code == "MENU_NAME_NOTICE"
    assert raised.value.reason_code in menu_ai.MENU_INTERPRETATION_REASON_CODES


@pytest.mark.parametrize("is_menu", [None, 1, 0, "true", "false"])
def test_is_menu_must_be_a_boolean(is_menu):
    arguments = {"isMenu": is_menu, "menuNames": [], "mainCandidates": []}

    with pytest.raises(menu_ai.MenuInterpretationError) as raised:
        menu_ai.validate_tool_arguments(arguments, "DORMITORY", "밥")

    assert raised.value.reason_code == "INVALID_TOOL_ARGUMENTS"


def test_missing_is_menu_is_rejected():
    with pytest.raises(menu_ai.MenuInterpretationError) as raised:
        menu_ai.validate_tool_arguments(
            {"menuNames": ["밥"], "mainCandidates": [{"menuIndex": 0, "nameEn": "Rice"}]},
            "DORMITORY",
            "밥",
        )

    assert raised.value.reason_code == "INVALID_TOOL_ARGUMENTS"


def test_system_prompt_decides_is_menu_first():
    assert menu_ai.SYSTEM_PROMPT.index("isMenu") < menu_ai.SYSTEM_PROMPT.index("menuNames")
    assert "Never turn a sentence, greeting, or notice into a menu name." in menu_ai.SYSTEM_PROMPT
