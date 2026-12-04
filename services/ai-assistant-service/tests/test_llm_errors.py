"""Azure OpenAI error handling: 429 with back-off, timeout retry, content filter (input + output)."""
from types import SimpleNamespace

import httpx
import openai
import pytest

from app.common import ApiError
from app.config import Settings
from app.llm import ContentFilteredError, LLMClient, LLMUnavailableError

REQ = httpx.Request("POST", "https://example.openai.azure.com/openai/deployments/x/chat/completions")


def ok_response(content="hi", finish="stop"):
    return SimpleNamespace(
        choices=[SimpleNamespace(message=SimpleNamespace(content=content, tool_calls=None), finish_reason=finish)],
        usage=SimpleNamespace(prompt_tokens=10, completion_tokens=5, total_tokens=15))


def rate_limit_error(retry_after="2"):
    resp = httpx.Response(429, headers={"retry-after": retry_after}, request=REQ)
    return openai.RateLimitError("Too Many Requests", response=resp, body=None)


def content_filter_error():
    resp = httpx.Response(400, request=REQ)
    body = {"code": "content_filter", "message": "The response was filtered due to the prompt triggering content management policy."}
    return openai.BadRequestError("content_filter", response=resp, body=body)


class FakeCompletions:
    def __init__(self, outcomes):
        self.outcomes = list(outcomes)
        self.calls = 0

    def create(self, **kwargs):
        self.calls += 1
        o = self.outcomes.pop(0)
        if isinstance(o, Exception):
            raise o
        return o


def make_client(outcomes, retries=3):
    s = Settings()
    s.chat_deployment, s.llm_max_retries, s.llm_backoff_base_seconds = "gpt-test", retries, 0.01
    comp = FakeCompletions(outcomes)
    fake = SimpleNamespace(chat=SimpleNamespace(completions=comp))
    sleeps = []
    return LLMClient(s, client=fake, sleep=sleeps.append), comp, sleeps


def call(llm):
    return llm.chat([{"role": "user", "content": "x"}], temperature=0, top_p=1, max_tokens=10, purpose="test")


def test_429_retries_with_retry_after_then_succeeds():
    llm, comp, sleeps = make_client([rate_limit_error("2"), ok_response()])
    res = call(llm)
    assert res.content == "hi" and comp.calls == 2
    assert sleeps == [2.0]  # honoured Retry-After header


def test_429_persistent_raises_rate_limited_after_retries():
    llm, comp, sleeps = make_client([rate_limit_error("1")] * 4, retries=3)
    with pytest.raises(LLMUnavailableError) as e:
        call(llm)
    assert e.value.code == "LLM_RATE_LIMITED" and comp.calls == 4 and len(sleeps) == 3


def test_timeout_retries_with_exponential_backoff():
    llm, comp, sleeps = make_client([openai.APITimeoutError(request=REQ), openai.APITimeoutError(request=REQ), ok_response()])
    assert call(llm).content == "hi"
    assert comp.calls == 3 and len(sleeps) == 2 and sleeps[1] > sleeps[0] * 1.2 - 0.6


def test_timeout_exhausted():
    llm, _, _ = make_client([openai.APITimeoutError(request=REQ)] * 2, retries=1)
    with pytest.raises(LLMUnavailableError) as e:
        call(llm)
    assert e.value.code == "LLM_TIMEOUT" and e.value.status == 503


def test_prompt_content_filter_is_not_retried():
    llm, comp, _ = make_client([content_filter_error()])
    with pytest.raises(ContentFilteredError) as e:
        call(llm)
    assert e.value.stage == "input" and comp.calls == 1


def test_output_content_filter_detected():
    llm, _, _ = make_client([ok_response(content="", finish="content_filter")])
    with pytest.raises(ContentFilteredError) as e:
        call(llm)
    assert e.value.stage == "output"


def test_auth_error_is_clear_config_error():
    resp = httpx.Response(401, request=REQ)
    llm, comp, _ = make_client([openai.AuthenticationError("bad key", response=resp, body=None)])
    with pytest.raises(ApiError) as e:
        call(llm)
    assert e.value.code == "LLM_CONFIG_ERROR" and comp.calls == 1
