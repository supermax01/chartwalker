"""Minimal client for OpenAI-compatible chat servers (mlx-vlm, mlx-lm, llama.cpp).

Standard library only. Local servers only: the base URL must be on localhost.
"""

from __future__ import annotations

import base64
import json
import time
import urllib.request
from dataclasses import dataclass, field

from chartwalker.sandbox import assert_local, local_urlopen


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
    last_usage: dict = field(default_factory=dict)

    def __post_init__(self) -> None:
        assert_local(self.base_url)

    def complete(self, messages: list[dict], **params) -> tuple[dict, float]:
        """POST /chat/completions; returns (message dict, seconds)."""
        body = json.dumps({"model": self.model, "messages": messages, **params}).encode()
        req = urllib.request.Request(
            f"{self.base_url}/chat/completions",
            data=body,
            headers={"Content-Type": "application/json"},
        )
        t0 = time.monotonic()
        with local_urlopen(req, timeout=self.timeout) as resp:
            data = json.load(resp)
        self.last_usage = data.get("usage") or {}
        return data["choices"][0]["message"], time.monotonic() - t0
