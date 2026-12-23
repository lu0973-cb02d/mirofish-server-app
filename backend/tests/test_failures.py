"""What the user is told about a failed step, and how patiently a model is asked."""

from types import SimpleNamespace

import httpx
import openai
import pytest
from zep_cloud.core.api_error import ApiError as ZepApiError

from app.utils import llm_client
from app.utils.errors import Explained, Refused
from app.utils.failures import explain_failure
from app.utils.llm_client import LLMClient, LLMResponseError, with_patience

REQUEST = httpx.Request("POST", "https://model.invalid/v1/chat/completions")


def openai_error(status, message="no"):
    return openai.APIStatusError(message, response=httpx.Response(status, request=REQUEST), body=None)


def caused_by(cause):
    try:
        raise RuntimeError("上一步没做完") from cause
    except RuntimeError as error:
        return error


@pytest.mark.parametrize("error, expected", [
    (Explained("资料是空的。"), "资料是空的。"),
    (Refused("正在写报告。", 409), "正在写报告。"),
    (LLMResponseError("truncated", finish_reason="length"), "输出上限"),
    (LLMResponseError("invalid JSON"), "没有按要求的格式回答"),
    (openai_error(401), "密钥"),
    (openai.APIConnectionError(request=REQUEST), "连不上模型服务"),
    (openai.APITimeoutError(request=REQUEST), "模型服务迟迟没有回应"),
    (ZepApiError(status_code=401), "Zep 密钥失效"),
    (ZepApiError(status_code=429), "Zep 限流或额度用完了"),
    (ZepApiError(status_code=404), "换回建图谱时用的 Zep 连接"),
    (ZepApiError(status_code=418), "HTTP 418"),
    (httpx.ConnectError("refused"), "连不上 Zep"),
    (RuntimeError("别的问题"), "别的问题"),
])
def test_every_service_has_its_own_explanation(error, expected):
    assert expected in explain_failure(error)
    assert expected in explain_failure(caused_by(error)) or type(error) is RuntimeError


def test_the_model_client_wrapping_a_network_error_is_not_taken_for_zep():
    error = openai.APIConnectionError(request=REQUEST)
    error.__cause__ = httpx.ConnectError("refused")
    assert "模型" in explain_failure(error) and "Zep" not in explain_failure(error)


def test_what_the_provider_says_is_kept_short():
    text = explain_failure(openai_error(400, "Error code: 400 - " + "x" * 5000))
    assert text.startswith("模型服务拒绝了请求：Error code: 400") and len(text) < 350


@pytest.mark.parametrize("message, shown", [
    ("模型服务拒绝了请求（HTTP 400）：invalid 'model'", "模型服务拒绝了请求（HTTP 400）：invalid 'model'"),
    ("bad \"tools\"\nparameter", "模型服务拒绝了请求：bad \"tools\" parameter"),
])
def test_only_the_words_of_the_provider_are_shown(message, shown):
    body = {"error": {"message": message, "type": "invalid_request_error", "code": "upstream_rejected"}}
    assert explain_failure(openai_error(400, f"Error code: 400 - {body}")) == shown


def _ask(monkeypatch, *answers):
    waits, left = [], list(answers)
    monkeypatch.setattr(llm_client.time, "sleep", waits.append)

    def call():
        answer = left.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer
    return call, waits


def test_a_rate_limit_is_waited_out(monkeypatch):
    call, waits = _ask(monkeypatch, openai_error(429), openai_error(503), "好")
    assert with_patience(call) == "好" and waits == [5, 20]


@pytest.mark.parametrize("error", [openai_error(401), openai_error(429, "You exceeded your current quota"),
                                   LLMResponseError("invalid JSON")])
def test_waiting_is_not_tried_when_it_cannot_help(monkeypatch, error):
    call, waits = _ask(monkeypatch, error)
    with pytest.raises(type(error)):
        with_patience(call)
    assert waits == []


def test_patience_ends(monkeypatch):
    call, waits = _ask(monkeypatch, *[openai_error(429)] * 3)
    with pytest.raises(openai.APIStatusError):
        with_patience(call)
    assert waits == [5, 20]


def _answer(content, finish_reason="stop"):
    return SimpleNamespace(choices=[SimpleNamespace(finish_reason=finish_reason,
                                                    message=SimpleNamespace(content=content))])


@pytest.mark.parametrize("content, persona", [
    ('{"bio": "学生", "persona": "他在学校里很活', "他在学校里很活"),
    ('{"bio": "学生", "persona": "第一行\\n第二行\\', "第一行\n第二行"),
])
def test_a_long_text_that_was_cut_off_is_still_used(content, persona):
    assert LLMClient._parse_json_response(_answer(content, "length"), True) == {"bio": "学生", "persona": persona}
    with pytest.raises(LLMResponseError):
        LLMClient._parse_json_response(_answer(content, "length"))


@pytest.mark.parametrize("content", ['{"bio": "学生", "age', '{"bio": "学生", "age": 2', ""])
def test_an_answer_cut_off_elsewhere_is_not_repaired(content):
    with pytest.raises(LLMResponseError):
        LLMClient._parse_json_response(_answer(content, "length"), True)


def test_raw_line_breaks_inside_a_text_do_no_harm():
    assert LLMClient._parse_json_response(_answer('{"persona": "第一行\n第二行"}')) == {"persona": "第一行\n第二行"}
