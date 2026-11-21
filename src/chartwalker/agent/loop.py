"""The agent loop: observe, decide, act, until Done / Fail / step limit."""

from __future__ import annotations

import json
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Protocol

from chartwalker.agent import actions as A
from chartwalker.agent.env import BrowserEnv, Observation


class Policy(Protocol):
    name: str

    def reset(self, goal: str, width: int, height: int) -> None: ...

    def act(self, obs: Observation) -> A.Decision: ...


class BudgetExceeded(RuntimeError):
    pass


@dataclass
class StepRecord:
    index: int
    actions: list[dict]
    thought: str = ""
    raw: str = ""
    error: str = ""
    dialog: str | None = None
    usage: dict = field(default_factory=dict)
    screenshot: str = ""  # file name in the trajectory directory


@dataclass
class AgentRun:
    status: str  # done | fail | max_steps | budget | error
    answer: str | None = None
    reason: str = ""
    steps: list[StepRecord] = field(default_factory=list)
    usage: A.Usage = field(default_factory=A.Usage)
    dialogs: list[dict] = field(default_factory=list)
    seconds: float = 0.0
    actions: int = 0  # actions executed (a step can batch several)
    failed_actions: int = 0
    dialog_actions: int = 0


class Recorder:
    """Writes a trajectory: one PNG per observation plus steps.jsonl and run.json."""

    def __init__(self, directory: Path):
        self.dir = directory
        self.dir.mkdir(parents=True, exist_ok=True)
        self._log = (self.dir / "steps.jsonl").open("w")

    def screenshot(self, index: int, png: bytes, suffix: str = "") -> str:
        name = f"step_{index:03d}{suffix}.png"
        (self.dir / name).write_bytes(png)
        return name

    def step(self, rec: StepRecord) -> None:
        self._log.write(json.dumps(rec.__dict__, default=str) + "\n")
        self._log.flush()

    def finish(self, run: AgentRun, goal: str, policy: str) -> None:
        self._log.close()
        summary = {
            "goal": goal,
            "policy": policy,
            "status": run.status,
            "answer": run.answer,
            "reason": run.reason,
            "steps": len(run.steps),
            "actions": run.actions,
            "failed_actions": run.failed_actions,
            "dialog_actions": run.dialog_actions,
            "usage": run.usage.__dict__,
            "dialogs": run.dialogs,
            "seconds": round(run.seconds, 1),
        }
        (self.dir / "run.json").write_text(json.dumps(summary, indent=2, default=str))


def run_agent(
    policy: Policy,
    env: BrowserEnv,
    goal: str,
    *,
    max_steps: int = 30,
    recorder: Recorder | None = None,
) -> AgentRun:
    t0 = time.monotonic()
    run = AgentRun(status="max_steps")
    policy.reset(goal, env.width, env.height)

    def record(obs: Observation, d: A.Decision, error: str = "") -> None:
        run.usage += d.usage
        shot = (
            recorder.screenshot(len(run.steps), obs.screenshot, "_dialog" if obs.dialog else "")
            if recorder
            else ""
        )
        rec = StepRecord(
            index=len(run.steps),
            actions=[A.to_json(a) for a in d.actions],
            thought=d.thought,
            raw=d.raw[:4000],
            error=error,
            dialog=obs.dialog,
            usage=d.usage.__dict__,
            screenshot=shot,
        )
        run.steps.append(rec)
        if recorder:
            recorder.step(rec)

    def decide_dialog(obs: Observation) -> list[A.Action]:
        d = policy.act(obs)
        run.dialog_actions += sum(1 for a in d.actions if not isinstance(a, A.TERMINAL))
        record(obs, d)
        return d.actions

    env.dialog_decider = decide_dialog
    note = ""
    executed: int | None = None
    try:
        while len(run.steps) < max_steps:
            obs = env.observe(note, executed)
            d = policy.act(obs)
            note, error, terminal = "", "", None
            executed = 0
            env.dialog_interrupted = False
            for i, act in enumerate(d.actions):
                if isinstance(act, A.TERMINAL):
                    terminal = act
                    break
                env.batch_done = i
                error = env.execute(act)
                if error:
                    run.failed_actions += 1
                    note = f"The last action failed: {error}"
                    break
                run.actions += 1
                executed = i + 1
                if env.dialog_interrupted:
                    # The policy answered a dialog mid-batch and was told the rest of
                    # this batch did not run; its newest decision was the dialog answer.
                    executed = None
                    break
            record(obs, d, error)
            terminal = terminal or env.terminal
            if isinstance(terminal, A.Done):
                run.status, run.answer = "done", terminal.answer
                break
            if isinstance(terminal, A.Fail):
                run.status, run.reason = "fail", terminal.reason
                break
    except BudgetExceeded as e:
        run.status, run.reason = "budget", str(e)
    except Exception as e:  # noqa: BLE001 - a policy or driver crash ends the run, recorded
        run.status, run.reason = "error", f"{type(e).__name__}: {e}"
    finally:
        env.dialog_decider = None
    run.dialogs = list(env.dialogs)
    run.seconds = time.monotonic() - t0
    if recorder:
        recorder.finish(run, goal, policy.name)
    return run
