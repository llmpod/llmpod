"""Local state files shared by launcher.py and native_cli.py (stdlib only)."""

from __future__ import annotations

from dataclasses import dataclass
import json
from pathlib import Path


def _write(path: Path, text: str) -> None:
    tmp = path.with_suffix(".tmp")
    tmp.write_text(text)
    tmp.replace(path)


@dataclass
class GuardianState:
    guardian: int | None = None
    pid: int | None = None
    retries: int = 0
    reason: str = ""
    retry_at: float | None = None


@dataclass
class ProotState:
    mode: str
    results: list[str]


@dataclass(frozen=True)
class RollbackRecord:
    node_id: str
    target_version: str


def load_guardian(path: Path) -> GuardianState | None:
    try:
        data = json.loads(path.read_text())
    except (OSError, ValueError):
        return None
    return GuardianState(
        guardian=data.get("guardian"),
        pid=data.get("pid"),
        retries=data.get("retries", 0),
        reason=data.get("reason", ""),
        retry_at=data.get("retry_at"),
    )


def save_guardian(path: Path, value: GuardianState) -> None:
    _write(
        path,
        json.dumps(
            dict(
                guardian=value.guardian,
                pid=value.pid,
                retries=value.retries,
                reason=value.reason,
                retry_at=value.retry_at,
            )
        ),
    )


def load_proot(path: Path) -> ProotState:
    data = json.loads(path.read_text())
    return ProotState(mode=data["mode"], results=list(data["results"]))


def save_proot(path: Path, value: ProotState) -> None:
    _write(path, json.dumps(dict(mode=value.mode, results=value.results), ensure_ascii=False))


def load_rollbacks(path: Path) -> list[RollbackRecord]:
    if not path.exists():
        return []
    return [RollbackRecord(node_id, version) for node_id, version in json.loads(path.read_text())]


def save_rollbacks(path: Path, records: list[RollbackRecord]) -> None:
    _write(path, json.dumps([[record.node_id, record.target_version] for record in records]))
