"""One sentence for the user about a failed step, whichever service it came from."""

from typing import Optional

import httpx
from openai import OpenAIError
from zep_cloud.core.api_error import ApiError as ZepApiError

from .errors import Explained
from .llm_client import LLMResponseError
from .simulation_scripts import failure_text
from .zep import zep_failure


def explain_failure(error: BaseException) -> str:
    # Our own exceptions say what was being done. What went wrong there is their cause.
    cause: Optional[BaseException] = error
    while cause is not None:
        if isinstance(cause, Explained):
            return str(cause)
        if isinstance(cause, LLMResponseError):
            if cause.finish_reason == "length":
                return "模型写到一半就到了输出上限。请换一个单次输出更长的模型，然后重试。"
            return "模型几次都没有按要求的格式回答。请重试，或换一个能力更强的模型。"
        if isinstance(cause, OpenAIError):
            return failure_text.explain(cause)
        # The model client wraps its connection errors, so a bare one comes from Zep.
        if isinstance(cause, (ZepApiError, httpx.TransportError)):
            reason = zep_failure(cause) or f"Zep 没能处理这次请求（HTTP {getattr(cause, 'status_code', None)}）"
            return f"{reason}。请检查 Zep 的密钥、额度和网络，然后重试。"
        cause = cause.__cause__
    return failure_text.explain(error)
