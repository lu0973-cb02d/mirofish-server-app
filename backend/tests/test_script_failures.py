"""Raw provider errors must end up as the right advice.

The messages below are examples written from memory of how providers usually word these errors.
"""

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from failure_text import classify, explain, explain_exit  # noqa: E402


class ApiError(Exception):
    def __init__(self, status_code, message):
        super().__init__(message)
        self.status_code = status_code


def code(status, message):
    """The text the OpenAI client gives an HTTP error, which is all camel keeps of it."""
    return f"Error code: {status} - {{'error': {{'message': \"{message}\"}}}}"


EXAMPLES = [
    ("quota", code(429, "You exceeded your current quota, please check your plan and billing details. "
                        "'type': 'insufficient_quota'")),  # OpenAI
    ("quota", code(402, "Insufficient Balance")),  # DeepSeek
    ("quota", ApiError(402, "Insufficient credits")),  # OpenRouter
    ("quota", code(429, "您当前账户余额不足，请充值后重试")),
    ("auth", code(401, "Incorrect API key provided: sk-xx. You can find your API key at ...")),
    ("auth", code(401, "Authentication Fails, Your api key is invalid")),  # DeepSeek
    ("auth", code(401, "Incorrect API key provided. 'code': 'invalid_api_key'")),  # 通义
    ("auth", code(400, "API key not valid. Please pass a valid API key.")),  # Gemini
    ("auth", code(403, "Project does not have access to model gpt-4o")),
    ("model", code(404, "The model `gpt-9` does not exist or you do not have access to it.")),
    ("model", code(404, 'model \\"llama9\\" not found, try pulling it first')),  # Ollama
    ("context", code(400, "This model's maximum context length is 65536 tokens. However, you requested 70000.")),
    ("context", code(400, "'code': 'context_length_exceeded'")),
    ("busy", code(429, "Rate limit reached for gpt-4o-mini on tokens per min (TPM). Please try again in 6s.")),
    ("busy", code(429, "Request was rejected due to rate limiting. Details: TPM limit reached.")),  # 硅基流动
    ("busy", "Unable to process messages: " + code(429, "Too many requests")),  # as camel wraps it
    ("timeout", "Request timed out."),
    ("timeout", "Async step timed out after 180.0s"),
    ("network", "Connection error."),
    ("network", "[Errno -2] Name or service not known"),
    ("server", code(503, "The engine is currently overloaded, please try again later")),
    ("server", code(500, "model requires more system memory (8.4 GiB) than is available")),  # Ollama
    ("filtered", code(400, "Content Exists Risk")),  # DeepSeek
    ("filtered", code(400, "Input data may contain inappropriate content. 'code': 'data_inspection_failed'")),  # 通义
    ("filtered", code(400, "The response was filtered due to the content management policy. 'code': 'content_filter'")),
    ("rejected", code(400, "registry.ollama.ai/library/gemma:latest does not support tools")),
    ("disk", "sqlite3.OperationalError: database or disk is full"),
    ("memory", "RuntimeError: std::bad_alloc"),
    ("install", "ModuleNotFoundError: No module named 'oasis'"),
    ("unknown", "KeyError: 'username'"),
    ("unknown", "PermissionError: [Errno 13] Permission denied: 'twitter_simulation.db'"),
    ("unknown", "报告第 2 节没有内容"),
]


@pytest.mark.parametrize("kind, error", EXAMPLES)
def test_provider_messages(kind, error):
    assert classify(error).kind == kind


@pytest.mark.parametrize("kind, error", [
    ("auth", ApiError(401, "rate limit")),
    ("server", ApiError(500, "upstream request timed out")),
    ("busy", ApiError(429, "connection error")),
    ("model", code(404, "invalid api key")),
    ("busy", code(429, "Your prompt has sensitive words")),  # the filter is only read from 400 and 403
])
def test_status_code_beats_the_wording(kind, error):
    assert classify(error).kind == kind


@pytest.mark.parametrize("message", [
    # OpenAI free and low tiers
    "Rate limit reached for gpt-4o-mini on requests per min (RPM): Limit 3, Used 3. Please try again in 20s. "
    "You can increase your rate limit by adding a payment method at https://platform.openai.com/account/billing.",
    # Gemini words its per-minute limit like this
    "You exceeded your current quota, please check your plan and billing details. 'status': 'RESOURCE_EXHAUSTED'",
    # 通义 compatible mode, per-minute token limit
    "You exceeded your current quota, please check your plan and billing details. For details, see: "
    "https://help.aliyun.com/zh/model-studio/error-code#token-limit 'code': 'insufficient_quota'",
])
def test_rate_limit_that_mentions_billing_is_still_a_rate_limit(message):
    assert classify(code(429, message)).kind == "busy"


@pytest.mark.parametrize("error", [
    code(403, "Sorry, your account balance is insufficient"),  # 硅基流动
    code(400, "Access denied, please make sure your account is in good standing. 'code': 'Arrearage'"),  # 通义
    code(403, "The request failed because your account has an overdue balance. 'code': 'AccountOverdueError'"),  # 方舟
])
def test_empty_account_wordings(error):
    assert classify(error).kind == "quota"


def test_case_sensitive_is_not_a_content_filter():
    assert classify(code(400, "Invalid model name. Model names are case-sensitive.")).kind == "rejected"


@pytest.mark.parametrize("labels, retryable", [("A（限流）；B（密钥不可用）", True), ("A（额度用完）；B（密钥不可用）", False)])
def test_router_summary_is_passed_on_with_advice(labels, retryable):
    message = f"所有模型来源都失败了：{labels}。"
    failure = classify(code(503, message))
    assert (failure.kind, failure.retryable) == ("sources", retryable)
    assert failure.summary == message + "请到模型设置里检查这些来源。"


def test_router_without_sources():
    assert classify(code(503, "没有可用的模型来源")).kind == "sources"


@pytest.mark.parametrize("error, said", [
    ("KeyError: 'x'", "KeyError: 'x'"),
    ("资料里没有这个人", "资料里没有这个人"),
    (code(400, "bad request"), "模型服务拒绝了请求：bad request"),  # without the client's wrapping
])
def test_explain_passes_the_words_on_when_there_is_no_known_cause(error, said):
    assert explain(error) == said
    assert "no" not in explain(code(401, "no"))


@pytest.mark.parametrize("exit_code", [-9, 137])
def test_silent_kill_means_out_of_memory(exit_code):
    assert explain_exit(exit_code, "[10:00:00] [社区论坛] 第 1 天 08:00，20/72 轮\n").kind == "memory"


def test_other_exit_codes_are_reported():
    failure = explain_exit(3, "")
    assert failure.kind == "unknown" and "退出码 3" in failure.summary


def test_code_lines_in_a_traceback_do_not_decide_the_cause():
    tail = ('Traceback (most recent call last):\n'
            '  File "run.py", line 3, in <module>\n'
            '    reply = client.get(timeout=30, out_of_memory=False)  # rate limit, connection error\n'
            "KeyError: 'choices'\n")
    assert explain_exit(1, tail).kind == "unknown"


def test_the_last_exception_is_the_cause():
    tail = ("openai.APITimeoutError: Request timed out.\n...\n"
            "Traceback (most recent call last):\nsqlite3.OperationalError: database or disk is full\n")
    assert explain_exit(1, tail).kind == "disk"


def test_kill_after_an_earlier_logged_model_error_is_still_out_of_memory():
    tail = ("camel.agents.chat_agent - ERROR - Model error: gpt-4o-mini\n"
            "Traceback (most recent call last):\n"
            "openai.InternalServerError: Error code: 500 - {'error': 'overloaded'}\n"
            "[10:00:00] [社区论坛] 第 1 天 18:00，40/72 轮\n")
    assert explain_exit(-9, tail).kind == "memory"
