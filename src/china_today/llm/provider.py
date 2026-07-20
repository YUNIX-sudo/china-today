"""LLMProvider abstraction — swap/combine backends via config, not code edits.

Two backends:
- `local_llamacpp`: default. Talks to a `llama-server` (llama.cpp) HTTP
  endpoint with a GBNF grammar so output is guaranteed-valid JSON on any CPU.
- `anthropic_api`: optional escalation. Uses tool_use structured output for
  the same L2Result shape. Only reached when ESCALATION_ENABLED and the local
  verdict is borderline / whitelist-priority.

The router (`build_provider`) wires these together. Nothing above this layer
knows which backend answered.
"""

from __future__ import annotations

import json
from abc import ABC, abstractmethod
from pathlib import Path

import httpx
import structlog

from ..config import LLMConfig, Settings
from ..models import L2Result, Post, Priority

log = structlog.get_logger(__name__)

GRAMMAR_PATH = Path(__file__).with_name("grammar.gbnf")

SYSTEM_PROMPT = (
    "You are a news relevance filter for an editor covering topics that "
    "interest a Chinese audience: China, BRICS, sanctions, technology, "
    "geopolitics of East Asia, major economic and diplomatic events. "
    "Judge whether the post is relevant to that agenda. Rate importance 1-5 "
    "(5 = major, must-read; 1 = trivial). Give a short reasoning and a concise "
    "one-sentence summary. Respond only with the required JSON object."
)

# JSON schema mirrors L2Result — used for the Anthropic tool_use path.
_L2_SCHEMA = {
    "type": "object",
    "properties": {
        "is_relevant": {"type": "boolean"},
        "importance_score": {"type": "integer", "minimum": 1, "maximum": 5},
        "reasoning": {"type": "string"},
        "summary": {"type": "string"},
    },
    "required": ["is_relevant", "importance_score", "reasoning", "summary"],
}


def _user_prompt(post: Post) -> str:
    src = f"[{post.source.value}:{post.source_ref}]"
    return f"{src}\n\n{post.text.strip()}"


class LLMProvider(ABC):
    @abstractmethod
    async def analyze(self, post: Post) -> L2Result: ...

    async def wait_ready(self, *, timeout: float = 120.0) -> None:
        """Block until the backend can serve requests. Default: assume ready
        (e.g. a hosted API). Local backends override to poll a health endpoint.
        """
        return None

    async def close(self) -> None:  # override if backend holds resources
        return None


class LocalLlamaCpp(LLMProvider):
    """llama.cpp `llama-server` backend with grammar-constrained decoding."""

    def __init__(self, base_url: str, cfg: LLMConfig) -> None:
        self._url = base_url.rstrip("/")
        self._cfg = cfg
        self._grammar = GRAMMAR_PATH.read_text(encoding="utf-8")
        self._client = httpx.AsyncClient(timeout=120.0)

    async def wait_ready(self, *, timeout: float = 120.0) -> None:
        """Poll llama-server /health until it reports ready or timeout.

        The `llm` container loads the GGUF at startup, which can take a while
        on a weak CPU. Without this, the L2 worker would fail its first batch
        of requests while the model is still loading.
        """
        import asyncio
        import time

        deadline = time.monotonic() + timeout
        delay = 1.0
        while True:
            try:
                resp = await self._client.get(f"{self._url}/health")
                if resp.status_code == 200:
                    log.info("llm.ready", url=self._url)
                    return
            except Exception:  # noqa: BLE001 — server not up yet
                pass
            if time.monotonic() >= deadline:
                log.warning("llm.health_timeout", url=self._url, timeout=timeout)
                return
            await asyncio.sleep(delay)
            delay = min(delay * 1.5, 10.0)

    async def analyze(self, post: Post) -> L2Result:
        # llama-server /completion: prompt via chat template + grammar.
        payload = {
            "messages": [
                {"role": "system", "content": SYSTEM_PROMPT},
                {"role": "user", "content": _user_prompt(post)},
            ],
            "grammar": self._grammar,
            "temperature": self._cfg.temperature,
            "n_predict": self._cfg.max_tokens,
            "cache_prompt": True,
        }
        resp = await self._client.post(
            f"{self._url}/v1/chat/completions", json=payload
        )
        resp.raise_for_status()
        data = resp.json()
        content = data["choices"][0]["message"]["content"]
        return L2Result.model_validate_json(content)

    async def close(self) -> None:
        await self._client.aclose()


class AnthropicAPI(LLMProvider):
    """Optional escalation backend. Structured output via tool_use."""

    _TOOL = {
        "name": "report_relevance",
        "description": "Report the relevance analysis of a news post.",
        "input_schema": _L2_SCHEMA,
    }

    def __init__(self, api_key: str, model: str) -> None:
        from anthropic import AsyncAnthropic

        self._client = AsyncAnthropic(api_key=api_key)
        self._model = model

    async def analyze(self, post: Post) -> L2Result:
        msg = await self._client.messages.create(
            model=self._model,
            max_tokens=512,
            system=SYSTEM_PROMPT,
            tools=[self._TOOL],
            tool_choice={"type": "tool", "name": "report_relevance"},
            messages=[{"role": "user", "content": _user_prompt(post)}],
        )
        for block in msg.content:
            if block.type == "tool_use":
                return L2Result.model_validate(block.input)
        raise RuntimeError("Anthropic returned no tool_use block")

    async def close(self) -> None:
        await self._client.close()


class EscalatingProvider(LLMProvider):
    """Runs local first; escalates borderline/high-priority posts to Anthropic.

    Escalate when, after the local verdict:
    - the post is whitelist-priority HIGH, or
    - importance_score is within `escalation_score_margin` of the relevance
      threshold (i.e. the local model is unsure near the cut line).
    """

    def __init__(
        self, local: LLMProvider, remote: LLMProvider, cfg: LLMConfig
    ) -> None:
        self._local = local
        self._remote = remote
        self._cfg = cfg

    def _should_escalate(self, post: Post, result: L2Result) -> bool:
        if post.priority is Priority.HIGH:
            return True
        margin = self._cfg.escalation_score_margin
        return abs(result.importance_score - self._cfg.relevance_threshold) <= margin

    async def wait_ready(self, *, timeout: float = 120.0) -> None:
        await self._local.wait_ready(timeout=timeout)

    async def analyze(self, post: Post) -> L2Result:
        result = await self._local.analyze(post)
        if self._should_escalate(post, result):
            try:
                escalated = await self._remote.analyze(post)
                log.info(
                    "l2.escalated",
                    post_id=post.id,
                    local_score=result.importance_score,
                    remote_score=escalated.importance_score,
                )
                return escalated
            except Exception:  # noqa: BLE001 — remote failure must not drop the post
                log.exception("l2.escalation_failed", post_id=post.id)
        return result

    async def close(self) -> None:
        await self._local.close()
        await self._remote.close()


def build_provider(settings: Settings, cfg: LLMConfig) -> LLMProvider:
    """Assemble the provider from config. Single wiring point."""
    local = LocalLlamaCpp(settings.llamacpp_url, cfg)

    if not settings.escalation_enabled:
        return local
    if not settings.anthropic_api_key:
        log.warning("escalation.enabled_but_no_key — running local only")
        return local

    remote = AnthropicAPI(settings.anthropic_api_key, cfg.escalation_model)
    log.info("l2.provider", mode="escalating", escalation_model=cfg.escalation_model)
    return EscalatingProvider(local, remote, cfg)
