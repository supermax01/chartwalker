"""Minimal client for OpenAI-compatible chat servers (mlx-vlm, mlx-lm, llama.cpp, hosted APIs).

Standard library only. Defaults to localhost-only unless ``allow_remote=True``.
"""

from __future__ import annotations

import base64
import json
import time
import urllib.request
from dataclasses import dataclass, field
from urllib.parse import urlparse

from chartwalker import sandbox

_LOCAL_HOSTS = frozenset({"127.0.0.1", "localhost"})


def image_part(png: bytes) -> dict:
    return {
        "type": "image_url",
        "image_url": {"url": "data:image/png;base64," + base64.b64encode(png).decode()},
    }


@dataclass
class ChatClient:
    base_url: str = "http://127.0.0.1:8080/v1"
    model: str = "local"
    timeout: float = 600.0
    api_key: str | None = None
    allow_remote: bool = False
    extra_headers: dict[str, str] | None = None
    last_usage: dict = field(default_factory=dict)

    def __post_init__(self) -> None:
        self.base_url = self.base_url.rstrip("/")
        parsed = urlparse(self.base_url)
        if not self.allow_remote:
            sandbox.assert_local(self.base_url)
        elif parsed.scheme not in {"http", "https"} or not parsed.hostname:
            raise ValueError(
                f"Invalid remote base_url {self.base_url!r}: expected http(s) URL with hostname"
            )

    def complete(self, messages: list[dict], **params) -> tuple[dict, float]:
        """POST /chat/completions; returns (message dict, seconds)."""
        body = json.dumps({"model": self.model, "messages": messages, **params}).encode()
        headers = {"Content-Type": "application/json"}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"
        if self.extra_headers:
            headers.update(self.extra_headers)
        req = urllib.request.Request(
            f"{self.base_url}/chat/completions",
            data=body,
            headers=headers,
        )
        is_local = urlparse(self.base_url).hostname in _LOCAL_HOSTS
        opener = sandbox.local_urlopen if is_local else urllib.request.urlopen
        t0 = time.monotonic()
        with opener(req, timeout=self.timeout) as resp:
            data = json.load(resp)
        self.last_usage = data.get("usage") or {}
        return data["choices"][0]["message"], time.monotonic() - t0
