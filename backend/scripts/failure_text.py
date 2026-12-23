"""Raw errors in, one sentence the user can act on out. The original text stays available as detail.

Standard library only: shared by the simulation process and the engine.
"""

from __future__ import annotations

import re
from typing import NamedTuple, Optional


class Failure(NamedTuple):
    kind: str
    summary: str
    # Waiting can fix it. Everything else needs the user: a new key, money, another model.
    retryable: bool = False


QUOTA = Failure("quota", "模型账户的额度用完了或已欠费。充值或换一个模型来源后再试。")
AUTH = Failure("auth", "模型接口不接受当前的密钥。请在模型设置里检查密钥，以及它有没有这个模型的权限。")
MODEL = Failure("model", "模型接口找不到这个模型。请检查模型名称和接口地址。")
CONTEXT = Failure("context", "内容超出了模型一次能读的长度。请换用上下文更长的模型，或减少轮数。")
BUSY = Failure("busy", "模型服务限流，等待并重试后仍然被拒绝。过一会儿再试，或换一个限额更高的来源。", True)
TIMEOUT = Failure("timeout", "模型服务迟迟没有回应。请检查它是否正常，或换一个来源。", True)
NETWORK = Failure("network", "连不上模型服务。请检查网络和接口地址。", True)
SERVER = Failure("server", "模型服务出错，重试后仍然失败。过一会儿再试，或换一个来源。", True)
FILTERED = Failure("filtered", "模型服务的内容审查拦下了请求。可以换一个来源，或调整资料和问题的措辞。")
REJECTED = Failure("rejected", "模型服务拒绝了请求。常见原因是这个模型不支持函数调用，请换一个支持的模型。")
NO_SOURCE = Failure("sources", "没有可用的模型来源。请在模型设置里添加并排好顺序后再试。")
NO_TOOLS = Failure("no_tools", "模型一直没有按要求调用工具，角色没有产生任何行动。请换用支持函数调用的模型。")
MEMORY = Failure("memory", "内存不够，推演进程被系统结束了。请减少同时进行的推演，或给服务器加内存。")
DISK = Failure("disk", "磁盘空间不够了。清理空间后再试。")
INSTALL = Failure("install", "推演组件不完整。请重新安装或更新服务端。")
UNKNOWN = Failure("unknown", "推演进程意外退出。")
UNUSABLE = Failure("unusable", "模型返回的内容无法使用。请检查接口地址和模型名称，或换一个模型。")

_BY_STATUS = {401: AUTH, 402: QUOTA, 403: AUTH, 404: MODEL, 408: TIMEOUT, 429: BUSY}

_NO_MONEY = re.compile(
    r"insufficient[_ ](?:quota|balance|funds|credits)|balance is (?:insufficient|too low)|payment required"
    r"|exceeded[_ ](?:your )?current[_ ](?:token )?quota|plan and billing|billing[_ ](?:hard[_ ]limit|not[_ ]active)"
    r"|arrear|overdue|good standing|free ?tier.{0,40}(?:exhausted|only)|余额|欠费|额度(?:不足|用完|耗尽|已用)", re.I)

# Limits per minute that borrow those words: OpenAI adds a link to its billing page, Gemini and Alibaba Cloud
# call it "exceeded your current quota".
_PER_MINUTE = re.compile(
    r"rate[_ -]?limit|per[_ -]?min|\b[RT]PM\b|token-limit|(?:try again|retry) (?:in|after)|RESOURCE_EXHAUSTED", re.I)

_FILTER = re.compile(
    r"data_inspection|content[_ ](?:filter|policy)|content exists risk|(?<!case.)sensitive|内容安全|敏感", re.I)

# First match wins, so the specific causes come before the generic ones.
_BY_TEXT = (
    (DISK, r"No space left on device|database or disk is full"),
    (MEMORY, r"\bMemoryError\b|Cannot allocate memory|out of memory|std::bad_alloc"),
    (INSTALL, r"ModuleNotFoundError|ImportError|错误: 缺少依赖"),
    (CONTEXT, r"context[_ ]length|maximum context|max_tokens_exceeded|too many tokens|prompt is too long"),
    (AUTH, r"invalid[_ ]api[_ ]key|incorrect api key|api key not valid|unauthori[sz]ed|authentication[_ ]error"
           r"|(?<!\] )permission[_ ]denied|密钥不可用|密钥无效|缺少 API Key"),
    (MODEL, r"model[_ ]not[_ ]found|model .{0,80}(?:does not exist|not exist)|模型不存在"),
    (BUSY, r"rate[_ -]?limit|too many requests|限流"),
    (TIMEOUT, r"timed? ?out|timeout|超时"),
    (NETWORK, r"connection ?(?:error|refused|reset|aborted)|connect(?:ion)?error|getaddrinfo|name or service not known"
              r"|name resolution|network is unreachable|网络错误"),
    (SERVER, r"internal server error|bad gateway|service unavailable|overloaded|服务出错"),
)
_BY_TEXT = tuple((failure, re.compile(pattern, re.I)) for failure, pattern in _BY_TEXT)

# The Studio's model router reports every source it tried: "所有模型来源都失败了：A（限流）；B（密钥不可用）。"
_ROUTER = re.compile(r"所有模型来源都(?:失败了|被限流)：[^'\"]*?。")


def _from_router(text: str) -> Optional[Failure]:
    if "没有可用的模型来源" in text:
        return NO_SOURCE
    match = _ROUTER.search(text)
    if match is None:
        return None
    labels = set(re.findall(r"（([^（）]+)）", match.group()))
    temporary = labels & {"限流", "超时", "网络错误", "服务出错", "返回内容无效"}
    return Failure("sources", match.group() + "请到模型设置里检查这些来源。", bool(temporary))


def classify(error: object) -> Failure:
    """Why a model call failed, judged by its status code first and its wording second."""
    text = str(error)
    routed = _from_router(text)
    if routed is not None:
        return routed
    status = getattr(error, "status_code", None)
    if not isinstance(status, int):
        # camel wraps some errors and keeps only their text: "Error code: 429 - {...}".
        match = re.search(r"(?:Error code|HTTP|status(?: code)?)[: ]+([45]\d\d)\b", text, re.I)
        status = int(match.group(1)) if match else None
    # Providers disagree on the status for an empty account: 402, 403 and 429 are all in use.
    if status in (400, 402, 403, 429) and _NO_MONEY.search(text) and not (
            status == 429 and _PER_MINUTE.search(text)):
        return QUOTA
    if status in (400, 403) and _FILTER.search(text):
        return FILTERED
    if status in _BY_STATUS:
        return _BY_STATUS[status]
    if status is not None and status >= 500:
        return SERVER
    for failure, pattern in _BY_TEXT:
        if pattern.search(text):
            return failure
    return REJECTED if status is not None else UNKNOWN


def classify_call(error: object) -> Failure:
    """For a single model call. An error without a known cause is then not the process dying: camel could
    not use the answer, for example a tool that does not exist or a web page instead of JSON."""
    failure = classify(error)
    return UNUSABLE if failure is UNKNOWN else failure


# The model client prints the whole answer: "Error code: 400 - {'error': {'message': '...', 'code': ...}}".
_ANSWER = re.compile(r"""Error code: \d+ - \{.*?['"]message['"]: (?:'((?:[^'\\]|\\.)*)'|"((?:[^"\\]|\\.)*)")""", re.S)


def _said(error: object) -> str:
    """The error's own text, or only the provider's words when the model client has wrapped them."""
    text = str(error).strip()
    answer = _ANSWER.match(text)
    words = re.sub(r"\\(.)", lambda escape: " " if escape[1] in "nrt" else escape[1], answer[1] or answer[2] or "") if answer else ""
    return (words.strip() or text)[:300] or type(error).__name__


def explain(error: object) -> str:
    """One sentence for the user about a failed step. Without a known cause it is the error's own text."""
    failure = classify(error)
    if failure.kind not in ("unknown", "rejected"):
        return failure.summary
    text = _said(error)
    # The Studio's model router has already said that it was a refusal.
    routed = text.startswith(REJECTED.summary.split("。")[0])
    return text if failure.kind == "unknown" or routed else f"模型服务拒绝了请求：{text}"


def _last_exception(log_tail: str) -> str:
    """The exception that ended the process. The code lines above it mention timeouts and the like too."""
    lines = log_tail.strip().splitlines()
    for index in range(len(lines) - 1, -1, -1):
        if re.match(r"[\w.]*(?:Error|Exception)\b", lines[index]):
            return "\n".join(lines[index:])
    return "\n".join(lines[-5:])


def explain_exit(exit_code: Optional[int], log_tail: str) -> Failure:
    """Why the simulation process died, from its exit code and the end of its log."""
    # SIGKILL is what the kernel's out-of-memory killer sends. Errors in the log are older than that.
    if exit_code in (-9, 137):
        return MEMORY
    failure = classify(_last_exception(log_tail))
    if failure.kind != "unknown":
        return failure
    return Failure("unknown", f"推演进程意外退出（退出码 {exit_code}）。可以重新推演；反复出现时请查看详情。")
