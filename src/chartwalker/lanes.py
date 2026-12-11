"""Multi-lane isolated Docker Compose sandbox helpers for parallel evaluation."""

from __future__ import annotations

import json
import os
import subprocess
import tempfile
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

from chartwalker import sandbox


@dataclass(frozen=True)
class LaneConfig:
    index: int
    project_name: str
    web_port: int
    db_port: int
    openemr_container: str
    lock_path: Path


def allocate_lanes(n: int) -> list[LaneConfig]:
    """Allocate ``n`` isolated sandbox lane configurations (lane 0 matches defaults)."""
    if n < 1:
        raise ValueError(f"n must be >= 1, got {n}")
    tmpdir = Path(tempfile.gettempdir())
    lanes: list[LaneConfig] = []
    for k in range(n):
        if k == 0:
            project_name = "chartwalker"
            web_port = 8300
            db_port = 8320
            openemr_container = "chartwalker-openemr-1"
        else:
            project_name = f"chartwalker-lane-{k}"
            web_port = 8300 + k * 10
            db_port = 8320 + k * 10
            openemr_container = f"chartwalker-lane-{k}-openemr-1"
        lanes.append(
            LaneConfig(
                index=k,
                project_name=project_name,
                web_port=web_port,
                db_port=db_port,
                openemr_container=openemr_container,
                lock_path=tmpdir / f"chartwalker-sandbox-{db_port}.lock",
            )
        )
    return lanes


def lane_env(cfg: LaneConfig, base_env: Mapping[str, str] | None = None) -> dict[str, str]:
    """Return environment variables binding Chartwalker and Docker Compose to ``cfg``."""
    env = dict(os.environ if base_env is None else base_env)
    env.update(
        {
            "COMPOSE_PROJECT_NAME": cfg.project_name,
            "CHARTWALKER_WEB_PORT": str(cfg.web_port),
            "CHARTWALKER_DB_PORT": str(cfg.db_port),
            "CHARTWALKER_BASE_URL": f"http://127.0.0.1:{cfg.web_port}",
            "CHARTWALKER_OPENEMR_CONTAINER": cfg.openemr_container,
            "CHARTWALKER_LOCK_PATH": str(cfg.lock_path),
        }
    )
    return env


def compose_cmd(cfg: LaneConfig, *args: str) -> list[str]:
    """Build a ``docker compose -p <project> ...`` command for lane ``cfg``."""
    return ["docker", "compose", "-p", cfg.project_name, *args]


def shard_items[T](items: Sequence[T], n_lanes: int) -> list[list[T]]:
    """Deterministically shard ``items`` round-robin across ``n_lanes`` lanes."""
    if n_lanes < 1:
        raise ValueError(f"n_lanes must be >= 1, got {n_lanes}")
    shards: list[list[T]] = [[] for _ in range(n_lanes)]
    for idx, item in enumerate(items):
        shards[idx % n_lanes].append(item)
    return shards


def up_lanes(lanes: Sequence[LaneConfig]) -> None:
    """Start all configured sandbox lanes with ``docker compose up -d --wait``."""
    for cfg in lanes:
        subprocess.run(
            compose_cmd(cfg, "up", "-d", "--wait"),
            cwd=sandbox.REPO,
            env=lane_env(cfg),
            check=True,
        )


def down_lanes(lanes: Sequence[LaneConfig], *, volumes: bool = False) -> None:
    """Stop all configured sandbox lanes with ``docker compose down``."""
    args = ("down", "-v") if volumes else ("down",)
    for cfg in lanes:
        subprocess.run(
            compose_cmd(cfg, *args),
            cwd=sandbox.REPO,
            env=lane_env(cfg),
            check=True,
        )


def merge_lane_results(shard_paths: Sequence[Path], dst: Path) -> int:
    """Concatenate valid JSONL result lines from ``shard_paths`` into ``dst``."""
    lines: list[str] = []
    for path in shard_paths:
        if not path.exists():
            continue
        for raw in path.read_text(encoding="utf-8").splitlines():
            line = raw.strip()
            if not line:
                continue
            json.loads(line)
            lines.append(line)
    dst.parent.mkdir(parents=True, exist_ok=True)
    dst.write_text(("\n".join(lines) + "\n") if lines else "", encoding="utf-8")
    return len(lines)
