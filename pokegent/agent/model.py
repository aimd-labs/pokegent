"""One text completion from any chat endpoint: OpenAI-compatible or Anthropic Messages.

OpenAI-compatible covers Ollama, LM Studio, vLLM, llama.cpp, OpenRouter and most hosted APIs.
"""

from __future__ import annotations

import http.client
import ipaddress
import json
import random
import re
import time
import urllib.error
import urllib.request
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlsplit

RETRY_STATUS = frozenset({408, 409, 429, 500, 502, 503, 504, 529})
#: Answers with which servers refuse a picture for a model that cannot see. Others say "image".
REFUSED_STATUS = frozenset({400, 404, 415, 422, 501})


class ModelError(RuntimeError):
    """The endpoint cannot be used as configured, or stayed unavailable."""


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """A redirect would carry the API key to a host the user did not name."""

    def redirect_request(self, *_args, **_kwargs):
        return None


def is_loopback(url: str) -> bool:
    host = urlsplit(url).hostname or ""
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return host == "localhost"


@dataclass
class ChatModel:
    model: str
    base_url: str
    api_key: str = field(default="", repr=False)
    #: Room for reasoning models, which spend this budget before they answer.
    max_tokens: int = 8192
    timeout: float = 120.0
    attempts: int = 6
    #: Extra request fields for one server, for example ``{"temperature": 0.3}``.
    extra: dict[str, Any] = field(default_factory=dict)
    #: Send pictures. Turned off by itself when the endpoint refuses one.
    vision: bool = True
    sleep: Any = field(default=time.sleep, repr=False)

    def __post_init__(self) -> None:
        parts = urlsplit(self.base_url)
        if parts.scheme not in ("http", "https") or not parts.hostname:
            raise ModelError(f"not an http(s) URL: {self.base_url!r}")
        if parts.scheme == "http" and self.api_key and not is_loopback(self.base_url):
            raise ModelError("refusing to send an API key over plain http to another host")
        self.base_url = self.base_url.rstrip("/")
        self.anthropic = parts.hostname == "api.anthropic.com"
        self._opener = urllib.request.build_opener(_NoRedirect())

    def _message(self, message: Mapping[str, Any]) -> dict[str, Any]:
        """``image`` (a base64 PNG next to ``content``) in the form this API takes."""
        plain = {"role": message["role"], "content": message["content"]}
        if not self.vision or not message.get("image"):
            return plain
        picture = (
            {"type": "image", "source": {"type": "base64", "media_type": "image/png",
                                         "data": message["image"]}}
            if self.anthropic else
            {"type": "image_url",
             "image_url": {"url": f"data:image/png;base64,{message['image']}"}}
        )
        return {**plain, "content": [{"type": "text", "text": message["content"]}, picture]}

    def _request(self, system: str, messages: list[dict[str, str]]) -> urllib.request.Request:
        messages = [self._message(message) for message in messages]
        headers = {"Content-Type": "application/json", "User-Agent": "pokegent"}
        # A base URL that already names its version stays as it is (".../v1", ".../v1beta/openai").
        versioned = re.search(r"/v\d+[a-z0-9]*(/openai)?$", self.base_url)
        root = self.base_url if versioned else self.base_url + "/v1"
        body: dict[str, Any] = {"model": self.model, "max_tokens": self.max_tokens}
        if self.anthropic:
            url = root + "/messages"
            headers |= {"x-api-key": self.api_key, "anthropic-version": "2023-06-01"}
            body |= {"system": system, "messages": messages}
        else:
            url = root + "/chat/completions"
            if self.api_key:
                headers["Authorization"] = f"Bearer {self.api_key}"
            body["messages"] = [{"role": "system", "content": system}, *messages]
        body |= self.extra
        # ``null`` in extra removes a default field a server rejects (for example max_tokens).
        body = {key: value for key, value in body.items() if value is not None}
        return urllib.request.Request(url, data=json.dumps(body).encode("utf-8"), headers=headers)

    def complete(self, system: str, messages: list[dict[str, str]]) -> str:
        """The answer text. Transient failures are retried with growing, jittered pauses."""
        problem = ""
        for attempt in range(self.attempts):
            pause = min(30.0, 2.0**attempt) * random.uniform(0.75, 1.25)
            try:
                with self._opener.open(
                    self._request(system, messages), timeout=self.timeout
                ) as response:
                    data = json.loads(response.read())
                if not isinstance(data, dict) or not data.get("error"):
                    return self._text(data)
                problem = f"the answer is an error: {str(data['error'])[:500]}"
                if self.api_key:
                    problem = problem.replace(self.api_key, "***")
            except urllib.error.HTTPError as exc:
                detail = exc.read(500).decode("utf-8", "replace")
                if self.api_key:
                    detail = detail.replace(self.api_key, "***")
                problem = f"HTTP {exc.code}: {detail}"
                if "max_completion_tokens" in detail and "max_completion_tokens" not in self.extra:
                    # Newer OpenAI models renamed the limit and say so in the refusal.
                    self.extra = {**self.extra, "max_tokens": None,
                                  "max_completion_tokens": self.max_tokens}
                    continue
                if (self.vision and (exc.code in REFUSED_STATUS or "image" in detail)
                        and any(message.get("image") for message in messages)):
                    self.vision = False  # a text-only model: ask again without the picture
                    continue
                if exc.code not in RETRY_STATUS:
                    raise ModelError(problem) from None
                try:
                    pause = max(pause, min(60.0, float(exc.headers.get("Retry-After") or 0)))
                except ValueError:
                    pass
            except (OSError, http.client.HTTPException, ValueError) as exc:  # network, torn JSON
                problem = f"{type(exc).__name__}: {exc}"
            if attempt + 1 < self.attempts:
                self.sleep(pause)
        raise ModelError(f"{self.base_url} failed {self.attempts} times; last: {problem}")

    def _text(self, data: Any) -> str:
        try:
            if self.anthropic:
                return "".join(b["text"] for b in data["content"] if b.get("type") == "text")
            content = data["choices"][0]["message"].get("content")
        except (KeyError, IndexError, TypeError, AttributeError):
            raise ModelError("the endpoint did not answer with a chat completion") from None
        if isinstance(content, list):  # some servers return typed parts
            content = "".join(p.get("text", "") for p in content if isinstance(p, dict))
        return content or ""
