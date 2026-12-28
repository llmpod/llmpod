"""Local state files shared by launcher.py and native_cli.py (stdlib only)."""

from __future__ import annotations

from dataclasses import dataclass
import json
from pathlib import Path
import platform


def runtime_arch() -> str:
    machine = platform.machine()
    if machine == "x86_64":
        return "amd64"
    if machine in ("aarch64", "arm64"):
        return "arm64"
    raise ValueError(f"不支持的节点架构 {machine}")


def required_runtime(src: Path) -> str:
    # Preserve the original amd64 marker so existing launchers can still upgrade.
    arch = runtime_arch()
    path = src / ("RUNTIME" if arch == "amd64" else "RUNTIME.arm64")
    if not path.is_file():
        raise ValueError(f"此版本缺少 Linux {arch} 运行环境")
    return path.read_text().strip()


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
    try:
        rows = json.loads(path.read_text())
    except FileNotFoundError:
        return []
    if not isinstance(rows, list):
        raise ValueError("节点回滚记录格式错误")
    records = []
    for row in rows:
        if not isinstance(row, list) or len(row) != 2 or not all(isinstance(v, str) and v for v in row):
            raise ValueError("节点回滚记录缺少节点 ID 或版本")
        records.append(RollbackRecord(*row))
    return records


def save_rollbacks(path: Path, records: list[RollbackRecord]) -> None:
    _write(path, json.dumps([[record.node_id, record.target_version] for record in records]))
