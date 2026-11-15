"""Fara-1.5 (Microsoft) adapter, in the model's native format.

Fara emits a thought followed by
    <tool_call>{"name": "computer_use", "arguments": {"action": ..., ...}}</tool_call>
with coordinates normalised to a 1000x1000 display. The system prompt, action
space and loop conventions (task with the first screenshot, "Here is the next
screenshot" turns, last 3 screenshots kept, temperature 0) follow the reference
harness, https://github.com/microsoft/fara, Copyright (c) 2025 Microsoft,
MIT License (full text: LICENSES/fara-MIT.txt). Prompt text is adapted from
src/fara/agents/fara/_prompts.py and fara15_agent.py.

Fara is trained to stop before irreversible actions unless authorised, so the
harness appends one explicit authorisation sentence to every task (documented in
docs/agents.md); task texts are otherwise identical across agents.
"""

from __future__ import annotations

import ast
import json
import re

from chartwalker.agent import actions as A
from chartwalker.agent.env import Observation
from chartwalker.agent.policies.openai_compat import ChatClient, image_part

DISPLAY = 1000
MAX_IMAGES = 3  # screenshots kept in the conversation, as in the reference harness
AUTHORISATION = (
    " You have my explicit permission to fill in, save and submit forms in this EHR to "
    "complete this task. When you are done, terminate with your answer."
)
USER_MESSAGE = "Here is the next screenshot. Think about what to do next."
ABSENT_USER = (
    "I can't answer questions right now. Please complete the task with the information given."
)

IDENTITY = (
    "You are Fara, a computer use agent (CUA) specialized for web browsers. "
    "You are developed by Microsoft AI Frontiers. You assist users with "
    "completing and automating tasks that require the use of a web browser.\n\n"
    "The model was trained in the timeframe of January - April 2026. You can "
    "effectively perform tasks even beyond this range by accessing the web "
    "browser and using the latest information on the live web. But your "
    "knowledge cutoff is limited to early 2026, so you may not be aware of "
    "events or developments that occurred after that time, without explicitly "
    "browsing and searching for latest information on the web.\n\n"
    "This edition of the model was trained using SFT on top of "
    "Qwen3.5-9B, using a synthetic data mixture generated and "
    "developed by Microsoft AI Frontiers."
)

CRITICAL_POINTS = (
    "A critical point is a situation where we must pause and request information or confirmation from the user before "
    "proceeding. There are three types:\n\n"
    "Case 1: Missing User Information — The task requires personal information that the user has not provided (e.g., email, "
    "phone number, address, payment details). Never fabricate or assume personal information. Fill in only what the user has "
    "explicitly provided, then pause and ask for any missing required fields. (e.g., form requires phone number but user "
    "only gave name and email -> fill name and email, then ask for phone number.) If the user has provided all required "
    "information, proceed without stopping.\n\n"
    "Case 2: Underspecified Task — The task description is ambiguous or missing details needed to make a decision at the "
    "current step. Pause and ask for clarification. (e.g., user asks to book a flight but doesn't specify destination -> "
    "ask for destination.) If the user's instructions contain all information needed for the current decision, proceed "
    "without stopping.\n\n"
    "Case 3: Irreversible Action — We are about to perform an action that cannot be undone (e.g., submitting a form, "
    'completing a purchase, sending a message, deleting data). If the user explicitly authorized the action (e.g., "submit '
    'the form", "complete the purchase", "you have my permission to submit") -> proceed without stopping. If the user did '
    'NOT explicitly authorize the action -> stop and ask for confirmation. (e.g., "fill out a form" with no mention of '
    'submitting -> fill the form, then ask before submitting; "fill out and submit a form" -> fill and submit without '
    "stopping.)\n\n"
    "Only stop at a critical point if (1) required information is missing, (2) the task is ambiguous, OR (3) an irreversible "
    "action lacks explicit user authorization. If the user has provided all necessary information AND explicitly authorized "
    "the action, proceed without interruption."
)

ACTIONS = [
    "key", "type", "mouse_move", "left_click", "left_click_drag", "right_click", "double_click",
    "triple_click", "scroll", "hscroll", "visit_url", "history_back", "web_search",
    "read_page_answer_question", "pause_and_memorize_fact", "ask_user_question", "wait", "terminate",
]  # fmt: skip

TOOL = {
    "type": "function",
    "function": {
        "name": "computer_use",
        "description": (
            "Use a mouse and keyboard to interact with a computer, and take screenshots.\n"
            "* This is an interface to a desktop GUI. You do not have access to a terminal or applications menu. "
            "You must click on desktop icons to start applications.\n"
            "* Some applications may take time to start or process actions, so you may need to wait and take "
            "successive screenshots to see the results of your actions. E.g. if you click on Firefox and a window "
            "doesn't open, try wait and taking another screenshot.\n"
            f"* The screen's resolution is {DISPLAY}x{DISPLAY}.\n"
            "* Whenever you intend to move the cursor to click on an element like an icon, you should consult a "
            "screenshot to determine the coordinates of the element before moving the cursor.\n"
            "* If you tried clicking on a program or link but it failed to load, even after waiting, try adjusting "
            "your cursor position so that the tip of the cursor visually falls on the element that you want to click.\n"
            "* Make sure to click any buttons, links, icons, etc with the cursor tip in the center of the element. "
            "Don't click boxes on their edges."
        ),
        "parameters": {
            "properties": {
                "action": {
                    "description": "The action to perform.",
                    "enum": ACTIONS,
                    "type": "string",
                },
                "keys": {"description": "Required only by `action=key`.", "type": "array"},
                "text": {"description": "Required only by `action=type`.", "type": "string"},
                "coordinate": {
                    "description": "(x, y): The x (pixels from the left edge) and y (pixels from the top edge) "
                    "coordinates to move the mouse to.",
                    "type": "array",
                },
                "pixels": {
                    "description": "The amount of scrolling to perform. Positive values scroll up, negative values "
                    "scroll down. Required only by `action=scroll` and `action=hscroll`.",
                    "type": "number",
                },
                "url": {
                    "description": "The URL to visit. Required only by `action=visit_url`.",
                    "type": "string",
                },
                "query": {"description": "Required only by `action=web_search`.", "type": "string"},
                "fact": {
                    "description": "Required only by `action=pause_and_memorize_fact`.",
                    "type": "string",
                },
                "question": {
                    "description": "Required by `action=ask_user_question`.",
                    "type": "string",
                },
                "time": {
                    "description": "The seconds to wait. Required only by `action=wait`.",
                    "type": "number",
                },
                "answer": {
                    "description": "The final answer for the task. Required only by `action=terminate`.",
                    "type": "string",
                },
            },
            "required": ["action"],
            "type": "object",
        },
    },
}

SYSTEM = (
    IDENTITY
    + "\n\n"
    + CRITICAL_POINTS
    + "\n\nYou are provided with function signatures within <tools></tools> XML tags:\n<tools>\n"
    + json.dumps(TOOL, ensure_ascii=False)
    + "\n</tools>\n\nFor each function call, return a json object with function name and arguments "
    "within <tool_call></tool_call> XML tags:\n<tool_call>\n"
    '{"name": <function-name>, "arguments": <args-json-object>}\n</tool_call>'
)

KEY_NAMES = {"return": "Enter", "esc": "Escape", "ctrl": "Control", "cmd": "Meta", "space": " "}


def parse(message: str) -> tuple[str, dict]:
    """Split a Fara response into (thought, arguments)."""
    m = re.search(r"<tool_call>\s*(.*?)\s*</tool_call>", message, re.DOTALL)
    if not m:
        raise ValueError("no <tool_call> in response")
    thought = message[: m.start()].strip()
    text = m.group(1)
    try:
        call = json.loads(text)
    except json.JSONDecodeError:
        call = ast.literal_eval(text)
    return thought, call.get("arguments", call)


class FaraPolicy:
    name = "fara1.5-9b"

    def __init__(
        self,
        client: ChatClient,
        *,
        max_images: int = MAX_IMAGES,
        width: int = 1280,
        height: int = 800,
    ):
        self.client = client
        self.max_images = max_images
        self.width, self.height = width, height
        self.history: list[dict] = []
        self.last_description = ""
        self.asked = 0

    def reset(self, goal: str, width: int, height: int) -> None:
        self.width, self.height = width, height
        self.goal = goal + AUTHORISATION
        self.history = []
        self.last_description = ""
        self.asked = 0

    # -- conversation -----------------------------------------------------------------

    def _user_turn(self, obs: Observation) -> dict:
        if not self.history:
            text = self.goal
        else:
            parts = [self.last_description] if self.last_description else []
            if obs.note:
                parts.append(obs.note)
            if obs.dialog:
                parts.append(f'A browser dialog is open: "{obs.dialog}".')
            parts.append(USER_MESSAGE)
            text = "\n".join(parts)
        return {
            "role": "user",
            "content": [image_part(obs.screenshot), {"type": "text", "text": text}],
        }

    def _pruned(self) -> list[dict]:
        """Keep only the last `max_images` screenshots (text is kept)."""
        out, seen = [], 0
        for msg in reversed(self.history):
            if msg["role"] == "user" and isinstance(msg["content"], list):
                has_img = any(p.get("type") == "image_url" for p in msg["content"])
                if has_img and seen >= self.max_images:
                    msg = {
                        "role": "user",
                        "content": [p for p in msg["content"] if p.get("type") != "image_url"],
                    }
                seen += has_img
            out.append(msg)
        return list(reversed(out))

    def _px(self, coord) -> tuple[int, int]:
        x, y = float(coord[0]), float(coord[1])
        return round(x * self.width / DISPLAY), round(y * self.height / DISPLAY)

    # -- policy -----------------------------------------------------------------------

    def act(self, obs: Observation) -> A.Decision:
        self.history.append(self._user_turn(obs))
        messages = [{"role": "system", "content": SYSTEM}, *self._pruned()]
        msg, seconds = self.client.complete(messages, temperature=0, max_tokens=2048)
        content = msg.get("content") or ""
        self.history.append({"role": "assistant", "content": content})
        usage = A.Usage(seconds=seconds)
        try:
            thought, args = parse(content)
        except (ValueError, SyntaxError) as e:
            self.last_description = (
                f"Your last response could not be parsed ({e}). Use the tool-call format."
            )
            return A.Decision([A.Wait(0)], thought="", usage=usage, raw=content)
        action, decided = self._to_action(args)
        return (
            A.Decision(action, thought=thought, usage=usage, raw=content)
            if decided
            else A.Decision([A.Wait(0)], thought=thought, usage=usage, raw=content)
        )

    def _to_action(self, args: dict) -> tuple[list[A.Action], bool]:
        kind = args.get("action", "")
        c = args.get("coordinate")
        desc = ""
        acts: list[A.Action] = []
        if kind in ("left_click", "right_click", "double_click", "triple_click") and c:
            x, y = self._px(c)
            button = "right" if kind == "right_click" else "left"
            count = {"double_click": 2, "triple_click": 3}.get(kind, 1)
            acts, desc = (
                [A.Click(x, y, button, count)],
                f"I clicked at coordinates ({c[0]}, {c[1]}).",
            )
        elif kind == "mouse_move" and c:
            acts, desc = [A.MoveTo(*self._px(c))], f"I moved the cursor to ({c[0]}, {c[1]})."
        elif kind == "left_click_drag" and c:
            x2, y2 = self._px(c)
            acts, desc = (
                [A.Drag(self.width // 2, self.height // 2, x2, y2)],
                f"I dragged to ({c[0]}, {c[1]}).",
            )
        elif kind == "type":
            text = str(args.get("text", ""))
            acts, desc = [A.Type(text)], f"I typed '{text}'."
        elif kind == "key":
            keys = [KEY_NAMES.get(str(k).lower(), str(k)) for k in args.get("keys", [])]
            acts, desc = [A.Key("+".join(keys))], f"I pressed the following keys: {keys}"
        elif kind in ("scroll", "hscroll"):
            px = int(
                float(args.get("pixels", 0))
                * (self.height if kind == "scroll" else self.width)
                / DISPLAY
            )
            sx, sy = self.width // 2, self.height // 2
            acts = [A.Scroll(sx, sy, dy=-px)] if kind == "scroll" else [A.Scroll(sx, sy, dx=px)]
            desc = f"I scrolled {'up' if px > 0 else 'down'}."
        elif kind == "wait":
            secs = float(args.get("time", 1))
            acts, desc = [A.Wait(secs)], f"I waited {secs} seconds."
        elif kind == "terminate":
            return [A.Done(str(args.get("answer", "")))], True
        elif kind == "ask_user_question":
            self.asked += 1
            if self.asked > 1:
                return [A.Fail("asked the user again: " + str(args.get("question", "")))], True
            self.last_description = ABSENT_USER
            return [], False
        elif kind == "pause_and_memorize_fact":
            self.last_description = f"I memorized: {args.get('fact', '')}"
            return [], False
        elif kind in ("web_search", "visit_url", "history_back", "read_page_answer_question"):
            self.last_description = (
                f"The action '{kind}' is not available in this environment. Use the mouse and keyboard on the "
                "screen instead."
            )
            return [], False
        else:
            self.last_description = f"Unknown or incomplete action: {json.dumps(args)[:200]}"
            return [], False
        self.last_description = desc
        return acts, True
