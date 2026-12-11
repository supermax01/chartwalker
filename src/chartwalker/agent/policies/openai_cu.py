"""Universal OpenAI-compatible VLM computer-use policy.

Works with any OpenAI Chat Completions vision-language server (local or remote
via ``ChatClient``) that supports function tool calling or emits JSON tool calls
in message content.
"""

from __future__ import annotations

import ast
import datetime as dt
import json
import re
from typing import Any

from chartwalker.agent import actions as A
from chartwalker.agent import budget as _budget
from chartwalker.agent.budget import Budget
from chartwalker.agent.env import Observation
from chartwalker.agent.policies.openai_compat import ChatClient, image_part

ACTIONS = [
    "click",
    "double_click",
    "right_click",
    "move",
    "drag",
    "scroll",
    "type",
    "key",
    "wait",
    "done",
    "fail",
]

TOOL: dict[str, Any] = {
    "type": "function",
    "function": {
        "name": "computer_use",
        "description": (
            "Control the browser GUI via mouse and keyboard actions, or finish/fail the task."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "action": {
                    "type": "string",
                    "enum": ACTIONS,
                    "description": "The computer-use action to perform.",
                },
                "x": {"type": "number", "description": "Target x coordinate."},
                "y": {"type": "number", "description": "Target y coordinate."},
                "coordinate": {
                    "type": "array",
                    "items": {"type": "number"},
                    "description": "Alternative [x, y] coordinate pair.",
                },
                "x2": {"type": "number", "description": "End x coordinate for drag."},
                "y2": {"type": "number", "description": "End y coordinate for drag."},
                "end_coordinate": {
                    "type": "array",
                    "items": {"type": "number"},
                    "description": "Alternative [x2, y2] end coordinate for drag.",
                },
                "dx": {
                    "type": "number",
                    "description": "Horizontal scroll delta in pixels (positive = right).",
                },
                "dy": {
                    "type": "number",
                    "description": "Vertical scroll delta in pixels (positive = down).",
                },
                "direction": {
                    "type": "string",
                    "enum": ["up", "down", "left", "right"],
                    "description": "Optional scroll direction when dx/dy are omitted.",
                },
                "amount": {
                    "type": "number",
                    "description": "Optional scroll notches (100px each) when using direction.",
                },
                "text": {"type": "string", "description": "Text to type for action='type'."},
                "key": {
                    "type": "string",
                    "description": "Key or chord (e.g. 'Enter', 'Control+a') for action='key'.",
                },
                "keys": {
                    "type": ["array", "string"],
                    "description": "Alternative key list or string for action='key'.",
                },
                "seconds": {
                    "type": "number",
                    "description": "Seconds to wait for action='wait' (default 1.0).",
                },
                "answer": {
                    "type": "string",
                    "description": "Final response or answer for action='done'.",
                },
                "reason": {
                    "type": "string",
                    "description": "Failure reason for action='fail'.",
                },
            },
            "required": ["action"],
        },
    },
}

KEY_NAMES: dict[str, str] = {
    "return": "Enter",
    "enter": "Enter",
    "esc": "Escape",
    "escape": "Escape",
    "ctrl": "Control",
    "control": "Control",
    "cmd": "Meta",
    "meta": "Meta",
    "super": "Meta",
    "alt": "Alt",
    "shift": "Shift",
    "tab": "Tab",
    "backspace": "Backspace",
    "delete": "Delete",
    "space": " ",
    "up": "ArrowUp",
    "down": "ArrowDown",
    "left": "ArrowLeft",
    "right": "ArrowRight",
    "page_up": "PageUp",
    "pageup": "PageUp",
    "page_down": "PageDown",
    "pagedown": "PageDown",
    "home": "Home",
    "end": "End",
}

_WHEEL_PX = 100


def _normalize_key(raw: Any) -> str:
    if isinstance(raw, (list, tuple)):
        parts = [str(p) for p in raw if str(p).strip()]
    else:
        text = str(raw or "").strip()
        if not text:
            raise ValueError("missing key specification")
        parts = text.split("+") if "+" in text else [text]
    normed = [KEY_NAMES.get(p.strip().lower(), p.strip()) for p in parts]
    return "+".join(normed)


def _decode_json_like(text: str) -> Any:
    stripped = text.strip()
    try:
        return json.loads(stripped)
    except json.JSONDecodeError:
        return ast.literal_eval(stripped)


def _extract_call_args(obj: Any) -> list[dict[str, Any]]:
    if isinstance(obj, list):
        out: list[dict[str, Any]] = []
        for item in obj:
            out.extend(_extract_call_args(item))
        return out
    if not isinstance(obj, dict):
        return []
    if isinstance(obj.get("function"), dict):
        fn = obj["function"]
        raw_args = fn.get("arguments", {})
        if isinstance(raw_args, str):
            raw_args = json.loads(raw_args)
        return [raw_args] if isinstance(raw_args, dict) and "action" in raw_args else []
    if "arguments" in obj:
        raw_args = obj["arguments"]
        if isinstance(raw_args, str):
            raw_args = json.loads(raw_args)
        return [raw_args] if isinstance(raw_args, dict) and "action" in raw_args else []
    if "action" in obj:
        return [obj]
    return []


def parse_content_tool_calls(content: str) -> tuple[str, list[dict[str, Any]]]:
    """Extract fallback JSON tool calls from message content.

    Supports ``<tool_call>...</tool_call>`` blocks, fenced ```` ```json ````
    blocks, and plain JSON objects/arrays.
    """
    text = (content or "").strip()
    if not text:
        return "", []

    # 1. <tool_call>...</tool_call>
    tc_matches = list(re.finditer(r"<tool_call>\s*(.*?)\s*</tool_call>", text, re.DOTALL))
    if tc_matches:
        calls: list[dict[str, Any]] = []
        for m in tc_matches:
            try:
                obj = _decode_json_like(m.group(1))
            except (ValueError, SyntaxError):
                continue
            calls.extend(_extract_call_args(obj))
        if calls:
            thought = re.sub(r"<tool_call>.*?</tool_call>", "", text, flags=re.DOTALL).strip()
            return thought, calls

    # 2. ```json ... ``` or ``` ... ```
    fence_matches = list(
        re.finditer(r"```(?:json)?\s*(.*?)\s*```", text, re.DOTALL | re.IGNORECASE)
    )
    if fence_matches:
        calls = []
        for m in fence_matches:
            try:
                obj = _decode_json_like(m.group(1))
            except (ValueError, SyntaxError):
                continue
            calls.extend(_extract_call_args(obj))
        if calls:
            thought = re.sub(
                r"```(?:json)?\s*.*?\s*```", "", text, flags=re.DOTALL | re.IGNORECASE
            ).strip()
            return thought, calls

    # 3. Plain JSON object/array (full string or embedded JSON)
    decoder = json.JSONDecoder()
    for idx, ch in enumerate(text):
        if ch not in "{[":
            continue
        try:
            obj, end_idx = decoder.raw_decode(text, idx)
        except json.JSONDecodeError:
            continue
        calls = _extract_call_args(obj)
        if calls:
            thought = (text[:idx] + text[end_idx:]).strip()
            return thought, calls

    return text, []


class OpenAIComputerUse:
    """Universal OpenAI-compatible VLM policy implementing ``Policy``."""

    def __init__(
        self,
        client: ChatClient,
        max_images: int = 4,
        coord_mode: str = "norm1000",
        price_in: float | None = None,
        price_out: float | None = None,
        context_window: int | None = None,
        budget: Budget | None = None,
        model_label: str | None = None,
        *,
        max_tokens: int = 2048,
        temperature: float = 0.0,
    ) -> None:
        if coord_mode not in {"norm1000", "pixels"}:
            raise ValueError(
                f"unsupported coord_mode {coord_mode!r}; expected 'norm1000' or 'pixels'"
            )
        self.client = client
        self.max_images = max_images
        self.coord_mode = coord_mode
        self.price_in = price_in
        self.price_out = price_out
        self.context_window = context_window
        self.model_label = model_label
        self.max_tokens = max_tokens
        self.temperature = temperature

        model_key = model_label or getattr(client, "model", None) or "openai-cu"
        self.name = model_key
        self._has_pricing = (
            price_in is not None or price_out is not None or model_key in _budget.PRICES
        )
        self.budget: Budget | None = budget or (_budget.Budget() if self._has_pricing else None)

        self.goal = ""
        self.width = 1280
        self.height = 800
        self.cursor = (640, 400)
        self.history: list[dict[str, Any]] = []
        self.pending_tool_calls: list[dict[str, Any]] = []
        self.last_feedback = ""

    def reset(self, goal: str, width: int, height: int) -> None:
        self.goal = goal
        self.width = width
        self.height = height
        self.cursor = (width // 2, height // 2)
        self.history = []
        self.pending_tool_calls = []
        self.last_feedback = ""

    def _system_prompt(self) -> str:
        today_utc = dt.datetime.now(dt.UTC).date().isoformat()
        if self.coord_mode == "norm1000":
            coord_desc = (
                "Coordinates (x, y) use a normalized 0..1000 grid where (0, 0) is top-left "
                "and (1000, 1000) is bottom-right."
            )
        else:
            coord_desc = (
                f"Coordinates (x, y) are in viewport pixels ({self.width}x{self.height}, "
                "origin top-left)."
            )
        return (
            "You are operating OpenEMR, an electronic health record, in a sandbox containing "
            "synthetic patients only. Complete the user's task by calling the `computer_use` "
            "tool to inspect and interact with the browser UI.\n"
            f"Today's date (UTC) is {today_utc}.\n"
            f"{coord_desc}\n"
            "If a native browser dialog is reported, dismiss or accept it by clicking OK/Cancel "
            "or pressing Enter/Escape. Verify important state changes visually before finishing. "
            "When the task is complete, call `computer_use` with action='done' and provide "
            "your final answer; if the task cannot be completed, call action='fail'."
        )

    def _scale_xy(self, raw_x: float, raw_y: float) -> tuple[int, int]:
        if self.coord_mode == "norm1000":
            return round(raw_x * self.width / 1000.0), round(raw_y * self.height / 1000.0)
        return round(raw_x), round(raw_y)

    def _extract_xy(
        self,
        args: dict[str, Any],
        *,
        coord_key: str = "coordinate",
        x_key: str = "x",
        y_key: str = "y",
    ) -> tuple[int, int] | None:
        coord = args.get(coord_key)
        if isinstance(coord, (list, tuple)) and len(coord) >= 2:
            return self._scale_xy(float(coord[0]), float(coord[1]))
        if args.get(x_key) is not None and args.get(y_key) is not None:
            return self._scale_xy(float(args[x_key]), float(args[y_key]))
        return None

    def _to_action(self, args: dict[str, Any]) -> A.Action:
        kind = str(args.get("action") or "").strip().lower()
        if kind in {"click", "left_click", "double_click", "right_click", "middle_click"}:
            xy = self._extract_xy(args)
            if xy is None:
                raise ValueError(f"{kind} requires coordinates (x, y or coordinate)")
            self.cursor = xy
            button = (
                "right"
                if kind == "right_click"
                else ("middle" if kind == "middle_click" else "left")
            )
            count = 2 if kind == "double_click" else 1
            return A.Click(xy[0], xy[1], button=button, count=count)
        if kind in {"move", "mouse_move"}:
            xy = self._extract_xy(args)
            if xy is None:
                raise ValueError(f"{kind} requires coordinates (x, y or coordinate)")
            self.cursor = xy
            return A.MoveTo(xy[0], xy[1])
        if kind in {"drag", "left_click_drag"}:
            start = (
                self._extract_xy(args, coord_key="start_coordinate")
                or self._extract_xy(args, coord_key="coordinate")
                or self.cursor
            )
            end = self._extract_xy(args, coord_key="end_coordinate", x_key="x2", y_key="y2")
            if end is None and args.get("start_coordinate") is not None:
                end = self._extract_xy(args, coord_key="coordinate")
            if end is None:
                raise ValueError("drag requires end coordinates (x2, y2 or end_coordinate)")
            self.cursor = end
            return A.Drag(start[0], start[1], end[0], end[1])
        if kind == "scroll":
            xy = self._extract_xy(args) or self.cursor
            dx = args.get("dx")
            dy = args.get("dy")
            if dx is not None or dy is not None:
                px_dx = round(float(dx or 0))
                px_dy = round(float(dy or 0))
                return A.Scroll(xy[0], xy[1], dx=px_dx, dy=px_dy)
            direction = str(args.get("direction") or "down").strip().lower()
            amount = round(float(args.get("amount", 3))) * _WHEEL_PX
            px_dx = {"left": -amount, "right": amount}.get(direction, 0)
            px_dy = {"up": -amount, "down": amount}.get(direction, 0)
            return A.Scroll(xy[0], xy[1], dx=px_dx, dy=px_dy)
        if kind == "type":
            return A.Type(str(args.get("text", "")))
        if kind == "key":
            raw_key = args.get("keys")
            if raw_key is None:
                raw_key = args.get("key")
            if raw_key is None:
                raw_key = args.get("text")
            return A.Key(_normalize_key(raw_key))
        if kind == "wait":
            secs = float(args.get("seconds", args.get("time", args.get("duration", 1.0))))
            return A.Wait(secs)
        if kind in {"done", "terminate"}:
            ans = args.get("answer")
            return A.Done(None if ans is None else str(ans))
        if kind == "fail":
            return A.Fail(str(args.get("reason", args.get("error", ""))))
        raise ValueError(f"unsupported computer_use action {kind!r}")

    def _append_pending_tool_results(self, obs: Observation) -> None:
        if not self.pending_tool_calls:
            return
        ran = obs.executed if obs.executed is not None else len(self.pending_tool_calls)
        for i, tc in enumerate(self.pending_tool_calls):
            tc_id = str(tc.get("id") or f"call_{i}")
            if i < ran:
                text = "OK"
            elif i == ran:
                text = obs.note or "The action failed."
            else:
                text = "Not executed: an earlier action in this turn failed."
            self.history.append({"role": "tool", "tool_call_id": tc_id, "content": text})
        self.pending_tool_calls = []

    def _user_turn(self, obs: Observation) -> dict[str, Any]:
        is_first = not any(m.get("role") == "user" for m in self.history)
        parts: list[str] = []
        if is_first:
            parts.append(self.goal)
        else:
            if self.last_feedback:
                parts.append(self.last_feedback)
            if obs.note:
                parts.append(obs.note)
            if not parts:
                parts.append("Here is the next screenshot.")
        if obs.dialog:
            parts.append(f'A browser dialog is open: "{obs.dialog}".')
        self.last_feedback = ""
        return {
            "role": "user",
            "content": [image_part(obs.screenshot), {"type": "text", "text": "\n".join(parts)}],
        }

    def _pruned_history(self) -> list[dict[str, Any]]:
        """Keep at most ``self.max_images`` most recent screenshots while preserving text."""
        out: list[dict[str, Any]] = []
        seen = 0
        for msg in reversed(self.history):
            if msg.get("role") == "user" and isinstance(msg.get("content"), list):
                has_img = any(p.get("type") == "image_url" for p in msg["content"])
                if has_img:
                    if seen >= self.max_images:
                        kept = [p for p in msg["content"] if p.get("type") != "image_url"]
                        msg = {"role": "user", "content": kept}
                    seen += 1
            out.append(msg)
        return list(reversed(out))

    def _compute_and_charge_usage(self, obs: Observation, seconds: float) -> A.Usage:
        raw_usage = getattr(self.client, "last_usage", None) or {}
        in_tok = int(raw_usage.get("prompt_tokens", raw_usage.get("input_tokens", 0)) or 0)
        out_tok = int(raw_usage.get("completion_tokens", raw_usage.get("output_tokens", 0)) or 0)
        usd = 0.0
        if self.price_in is not None or self.price_out is not None:
            pin = float(self.price_in or 0.0)
            pout = float(self.price_out or 0.0)
            usd = (in_tok * pin + out_tok * pout) / 1e6
        elif self.name in _budget.PRICES:
            usd = _budget.cost(self.name, in_tok, out_tok)
        if self.budget is not None and self._has_pricing:
            self.budget.charge(
                self.name,
                usd,
                step=obs.step,
                input_tokens=in_tok,
                output_tokens=out_tok,
            )
        return A.Usage(
            input_tokens=in_tok,
            output_tokens=out_tok,
            usd=usd,
            seconds=seconds,
        )

    def act(self, obs: Observation) -> A.Decision:
        self._append_pending_tool_results(obs)
        self.history.append(self._user_turn(obs))
        if self.budget is not None:
            self.budget.check()

        messages = [{"role": "system", "content": self._system_prompt()}, *self._pruned_history()]
        msg, seconds = self.client.complete(
            messages,
            tools=[TOOL],
            tool_choice="auto",
            temperature=self.temperature,
            max_tokens=self.max_tokens,
        )
        usage = self._compute_and_charge_usage(obs, seconds)

        content = msg.get("content") or ""
        tool_calls = msg.get("tool_calls") or []
        thought = str(msg.get("reasoning_content") or "").strip()

        if tool_calls:
            self.history.append({"role": "assistant", "content": content, "tool_calls": tool_calls})
            if not thought and content:
                thought = content.strip()
            call_args_list: list[dict[str, Any]] = []
            try:
                for tc in tool_calls:
                    fn = tc.get("function") or {}
                    raw_args = fn.get("arguments")
                    if isinstance(raw_args, str):
                        parsed_args = json.loads(raw_args or "{}")
                    elif isinstance(raw_args, dict):
                        parsed_args = raw_args
                    else:
                        raise TypeError("tool_call missing arguments")
                    call_args_list.append(parsed_args)
                acts = [self._to_action(a) for a in call_args_list]
            except (ValueError, TypeError, json.JSONDecodeError) as e:
                self.pending_tool_calls = list(tool_calls)
                self.last_feedback = f"Invalid computer_use arguments ({e}). Try again."
                return A.Decision(
                    [A.Wait(0)],
                    thought=thought,
                    usage=usage,
                    raw=json.dumps(tool_calls, default=str)[:4000],
                )
            self.pending_tool_calls = list(tool_calls)
            return A.Decision(
                acts,
                thought=thought,
                usage=usage,
                raw=json.dumps(tool_calls, default=str)[:4000],
            )

        # Fallback: JSON tool call inside message content
        self.history.append({"role": "assistant", "content": content})
        parsed_thought, fallback_calls = parse_content_tool_calls(content)
        if not thought:
            thought = parsed_thought
        if not fallback_calls:
            self.last_feedback = (
                "No valid `computer_use` tool call found. Call `computer_use` "
                "(use action='done' with answer when finished)."
            )
            return A.Decision([A.Wait(0)], thought=thought, usage=usage, raw=content[:4000])

        try:
            acts = [self._to_action(a) for a in fallback_calls]
        except (ValueError, TypeError) as e:
            self.last_feedback = f"Invalid computer_use arguments ({e}). Try again."
            return A.Decision([A.Wait(0)], thought=thought, usage=usage, raw=content[:4000])
        return A.Decision(acts, thought=thought, usage=usage, raw=content[:4000])
