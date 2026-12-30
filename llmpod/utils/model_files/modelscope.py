"""Manager 和 Node 共用的 ModelScope 仓库引用解析、URL 构造和文件清单查询。

仓库默认分支为 master。文件清单接口达到单次上限时可能静默截断，查询时按目录
递归补全，避免模型探测和下载看到不同的文件。调用方提供 HTTP 客户端和认证信息。
"""

from __future__ import annotations

import logging
import re
from typing import NamedTuple
from urllib.parse import quote, unquote, urlparse

import httpx

log = logging.getLogger(__name__)

# ModelScope 默认分支（HF 是 main）
MODELSCOPE_DEFAULT_REVISION = "master"

# ``repo/files`` 单次最多回这么些条目，超出部分静默丢弃（HTTP 200、Success=true，
# 响应里没有任何「还有更多」的标记）。正好等于这个数就意味着可能已经被截断——
# 少下的文件不会报错，容器起来才缺件，所以按「可能不完整」处理而不是当正常结果。
MODELSCOPE_LISTING_LIMIT = 3000

_SHA256_HEX = re.compile(r"[0-9a-fA-F]{64}")

# 补枚举最多发多少个请求：按 3000 条/次估算，够覆盖 150 万文件；超了说明目录结构
# 与「按目录切分」的假设不符（例如单目录内几千个文件），明确失败好过悄悄少下
_MAX_LISTING_REQUESTS = 500


class ModelScopeFile(NamedTuple):
    """文件清单里的一条：``path`` 仓库相对路径、``size`` 字节数、``sha256`` 可选哈希。"""

    path: str
    size: int | None
    sha256: str | None


class ModelScopeListing(NamedTuple):
    """一次清单获取的结果。

    ``files`` 是全仓 blob 清单；``short_commit`` 是服务端给的当前 commit 短 id
    （没有显式 revision 时用它钉版本）；``walked`` 表示是否走了分目录补枚举。
    """

    files: list[ModelScopeFile]
    short_commit: str | None
    walked: bool


class ModelScopeListingError(RuntimeError):
    """清单获取失败（仓库不存在、业务码非 200、补枚举用尽预算等）。"""


def parse_modelscope_ref(source_url: str) -> tuple[str, str | None, str | None, str | None]:
    """``source_url`` → ``(repo_id, endpoint, subpath, url_revision)``。

    - 裸 ``org/name``：``(org/name, None, None, None)``。
    - 仓库根 URL ``https://host/models/org/name``：endpoint 取 ``scheme://host``。
    - ``/resolve/{rev}/{subpath}`` 与 ``/file/view/{rev}/{subpath}``：同时取 rev 与 subpath。
    - ``/files``、``/summary`` 等页面视为仓库根，不带子路径。
    - 其他尾段按子路径处理；path 段做 URL decode。
    - 不合法（不足 ``org/name``）抛 ``ValueError``。

    endpoint 的 host 由调用方优先使用；裸 id 由调用方回落到 settings。
    """
    s = (source_url or "").strip()
    if not s:
        raise ValueError("ModelScope 仓库地址为空")

    if not s.startswith(("http://", "https://")):
        repo, subpath = _split_bare(s)
        return repo, None, subpath, None

    parsed = urlparse(s)
    endpoint = f"{parsed.scheme}://{parsed.netloc}" if parsed.scheme and parsed.netloc else None
    parts = [unquote(p) for p in parsed.path.split("/") if p]

    # 兼容带/不带 /models 前缀的 URL；取 models 之后的两段为组织/模型名
    start = parts.index("models") + 1 if "models" in parts else 0
    if len(parts) < start + 2:
        raise ValueError(f"无法从 URL 解析 ModelScope 仓库：{source_url}")
    repo = f"{parts[start]}/{parts[start + 1]}"
    rest = parts[start + 2 :]

    revision: str | None = None
    subpath: str | None = None
    if len(rest) >= 2 and rest[0] == "resolve":
        revision = rest[1]
        subpath = "/".join(rest[2:]) or None
    elif len(rest) >= 3 and rest[0] == "file" and rest[1] == "view":
        revision = rest[2]
        subpath = "/".join(rest[3:]) or None
    elif rest and rest[0] not in ("files", "summary", "file"):
        # 其他页面尾段（如 /discussions）忽略：子路径只认 resolve / file-view 两种明确形态
        subpath = None

    return repo, endpoint, subpath, revision


def _split_bare(s: str) -> tuple[str, str | None]:
    """裸 ``org/name[/subpath...]`` → ``(org/name, subpath)``。"""
    path = s.split("?", 1)[0].strip("/")
    if path.startswith("models/"):
        path = path[len("models/") :]
    parts = [p for p in path.split("/") if p]
    if len(parts) < 2:
        raise ValueError(f"ModelScope 仓库需为 组织/模型名：{s}")
    return f"{parts[0]}/{parts[1]}", "/".join(parts[2:]) or None


def modelscope_repo_api_url(endpoint: str, repo_id: str) -> str:
    """仓库元信息 URL（``/api/v1/models/{org}/{name}``）。"""
    return f"{endpoint.rstrip('/')}/api/v1/models/{quote(repo_id.strip('/'), safe='/')}"


def modelscope_files_api_url(endpoint: str, repo_id: str) -> str:
    """仓库文件清单 URL（``/api/v1/models/{org}/{name}/repo/files``）。"""
    return f"{modelscope_repo_api_url(endpoint, repo_id)}/repo/files"


def modelscope_resolve_url(endpoint: str, repo_id: str, revision: str, rel_path: str) -> str:
    """文件内容 URL（``/models/{org}/{name}/resolve/{rev}/{rel}``）。"""
    repo = quote(repo_id.strip("/"), safe="/")
    rev = quote((revision or "").strip("/"), safe="")
    rel = quote(rel_path.lstrip("/"), safe="/")
    return f"{endpoint.rstrip('/')}/models/{repo}/resolve/{rev}/{rel}"


def extract_modelscope_files(data: dict) -> list[ModelScopeFile]:
    """文件清单响应 → ``[ModelScopeFile]``，只保留 blob，路径去前导斜杠。

    ``Sha256`` 一并取出：它是下载完成后校验内容的唯一依据（响应头 ``X-Linked-Etag``
    只在 LFS 文件上有，且要额外发请求）。
    """
    out: list[ModelScopeFile] = []
    for item in (data.get("Data") or {}).get("Files") or []:
        if not isinstance(item, dict) or item.get("Type") != "blob":
            continue
        path = str(item.get("Path") or "").strip().lstrip("/")
        if not path:
            continue
        size = item.get("Size")
        if isinstance(size, bool) or not isinstance(size, int) or size < 0:
            size = None
        sha = item.get("Sha256")
        sha256 = sha.strip().lower() if isinstance(sha, str) and _SHA256_HEX.fullmatch(sha.strip()) else None
        out.append(ModelScopeFile(path, size, sha256))
    return out


def listing_may_be_truncated(data: dict) -> bool:
    """清单恰好等于服务端单次上限 → 可能被截断（多出来的条目已被静默丢弃）。"""
    files = (data.get("Data") or {}).get("Files") or []
    return len(files) >= MODELSCOPE_LISTING_LIMIT


def file_entries_missing(data: dict) -> bool:
    """响应的 ``Data.Files`` 是 ``null`` 而不是列表。

    出现过在 ``Root`` 指向不存在目录时：HTTP 200、``Code: 200``、``Files: null``。
    与「空目录」不同义——空目录回空列表，这里连列表都没有，说明服务端没找到那个子树。
    """
    return (data.get("Data") or {}).get("Files") is None


def latest_modelscope_short_id(data: dict) -> str | None:
    """文件清单响应里的 ``Data.LatestCommitter.ShortId``（可作 revision 的短 commit）。"""
    short = ((data.get("Data") or {}).get("LatestCommitter") or {}).get("ShortId")
    return str(short) if short else None


async def fetch_repo_files(
    client: httpx.AsyncClient,
    endpoint: str,
    repo_id: str,
    revision: str,
    *,
    root: str | None = None,
    recursive: bool = True,
    headers: dict[str, str] | None = None,
    label: str | None = None,
) -> dict:
    """请求一次 ``repo/files``，校验 HTTP 与 ModelScope 业务码后返回原始 JSON。

    ``root`` 非空时只列该子树（服务端 ``Root`` 参数）。``label`` 只用于错误文案。
    """
    params: dict[str, str] = {"Revision": revision, "Recursive": "true" if recursive else "false"}
    if root:
        params["Root"] = root
    shown = label or repo_id
    try:
        resp = await client.get(modelscope_files_api_url(endpoint, repo_id), params=params, headers=headers)
        resp.raise_for_status()
        data = resp.json()
    except Exception as e:
        raise ModelScopeListingError(
            f"无法访问 ModelScope 仓库 {shown}（{type(e).__name__}）；"
            "请检查仓库是否存在、是否公开，或私有仓库 token 是否有效"
        ) from e

    if not isinstance(data, dict):
        raise ModelScopeListingError(f"ModelScope 仓库 {shown} 响应不是 JSON 对象")
    code = data.get("Code")
    if str(code) != "200" or data.get("Success") is False:
        message = str(data.get("Message") or "")[:200]
        raise ModelScopeListingError(f"ModelScope 仓库 {shown} 返回错误 {code}: {message}")
    return data


async def list_repo_files(
    client: httpx.AsyncClient,
    endpoint: str,
    repo_id: str,
    revision: str,
    *,
    headers: dict[str, str] | None = None,
    label: str | None = None,
    subpath: str | None = None,
) -> ModelScopeListing:
    """列出仓库全部 blob；命中服务端单次上限时按目录补枚举。

    ``subpath`` 是调用方已经从用户那里拿到的收窄条件，只在补枚举走进死胡同时用来兜底
    （见 :func:`_walk_by_root`）——正常仓库走一次整仓请求，不会因为它多花请求。
    """
    data = await fetch_repo_files(client, endpoint, repo_id, revision, headers=headers, label=label)
    files = extract_modelscope_files(data)
    short_commit = latest_modelscope_short_id(data)
    shown = label or repo_id
    if not listing_may_be_truncated(data):
        return ModelScopeListing(files, short_commit, False)

    log.warning(
        "ModelScope 仓库 %s 的递归清单达到服务端单次上限 %d，改为按目录补枚举",
        shown,
        MODELSCOPE_LISTING_LIMIT,
    )
    # 补枚举一律钉到首轮拿到的 commit：分支在两次请求之间可能前进，那样补回来的
    # 文件可能不在我们最终用于下载的 revision 上（列得出来、下不到，404）
    walk_rev = (short_commit or "").strip() or revision
    walked = await _walk_by_root(
        client,
        endpoint,
        repo_id,
        walk_rev,
        root=None,
        headers=headers,
        label=shown,
        budget=[_MAX_LISTING_REQUESTS],
        subpath=subpath,
    )
    # 补枚举回来的清单同样要去重（Root 列出的 path 已带目录前缀，正常不会重叠，
    # 但服务端行为和 SDK 的实现都表明这里不该假设）
    unique: dict[str, ModelScopeFile] = {}
    for item in walked:
        unique.setdefault(item.path, item)
    if not unique:
        raise ModelScopeListingError(f"ModelScope 仓库 {shown} 补枚举后没有可下载文件")
    return ModelScopeListing(list(unique.values()), short_commit, True)


async def _walk_by_root(
    client: httpx.AsyncClient,
    endpoint: str,
    repo_id: str,
    revision: str,
    *,
    root: str | None,
    headers: dict[str, str] | None,
    label: str,
    budget: list[int],
    subpath: str | None = None,
) -> list[ModelScopeFile]:
    """列 ``root`` 子树（None = 仓库根）；该子树自身仍超限时拆成子目录继续。"""
    if budget[0] <= 0:
        raise ModelScopeListingError(
            f"ModelScope 仓库 {label} 文件过多，补枚举请求次数用尽"
            f"（{_MAX_LISTING_REQUESTS} 次）；请改用子路径（source_subpath）收窄范围"
        )
    budget[0] -= 1

    data = await fetch_repo_files(client, endpoint, repo_id, revision, root=root, headers=headers, label=label)
    if file_entries_missing(data):
        # ``Root`` 指向不存在的目录时服务端回 HTTP 200 + ``Code: 200`` + ``Files: null``
        # （实测）。git 不跟踪空目录，所以 null 只可能意味着「这个子树列不出来」——
        # 补枚举途中出现（目录被删、名字带多余空格）必须当场失败：静默当空目录会让
        # 最终下载的仓库少一整个子树，而调用方看起来一切正常。
        raise ModelScopeListingError(
            f"ModelScope 仓库 {label} 的目录 {root or '/'} 列不出文件（服务端返回 Files: null）；"
            "该目录可能不存在或已被删除，已中止以免下载出缺件的仓库"
        )
    if not listing_may_be_truncated(data):
        return extract_modelscope_files(data)

    # 该子树自己也到上限：列出直属一层，根级 blob 直接收，子目录各自递归
    budget[0] -= 1
    shallow = await fetch_repo_files(
        client, endpoint, repo_id, revision, root=root, recursive=False, headers=headers, label=label
    )
    entries = (shallow.get("Data") or {}).get("Files") or []
    if listing_may_be_truncated(shallow):
        # 直属条目（文件 + 子目录）本身达到上限：非递归清单同样被服务端静默截断，
        # 被丢掉的子目录不会进入下方递归，最终清单必缺件。先试子路径收窄，
        # 收不了就明确失败——与「拆不动」同口径，绝不返回残缺清单
        narrowed = await _narrow_by_subpath(
            client, endpoint, repo_id, revision, root=root, subpath=subpath, headers=headers, label=label
        )
        if narrowed is not None:
            return narrowed
        raise ModelScopeListingError(
            f"ModelScope 仓库 {label} 的目录 {root or '/'} 直属条目数达到服务端单次上限"
            f"（{MODELSCOPE_LISTING_LIMIT}），非递归列出也被截断，无法完整取得子目录集；"
            "请改用子路径（source_subpath）收窄范围"
        )
    out: list[ModelScopeFile] = extract_modelscope_files(shallow)
    subdirs = [
        str(entry.get("Path") or "").strip().lstrip("/")
        for entry in entries
        if isinstance(entry, dict) and entry.get("Type") == "tree"
    ]
    if not subdirs:
        narrowed = await _narrow_by_subpath(
            client, endpoint, repo_id, revision, root=root, subpath=subpath, headers=headers, label=label
        )
        if narrowed is not None:
            return narrowed
        raise ModelScopeListingError(
            f"ModelScope 仓库 {label} 的目录 {root or '/'} 内文件数超过服务端单次上限"
            f"（{MODELSCOPE_LISTING_LIMIT}）且没有可继续拆分的子目录；"
            "请改用子路径（source_subpath）收窄范围"
        )
    for subdir in subdirs:
        if not subdir:
            continue
        out.extend(
            await _walk_by_root(
                client,
                endpoint,
                repo_id,
                revision,
                root=subdir,
                headers=headers,
                label=label,
                budget=budget,
                subpath=subpath,
            )
        )
    return out


async def _narrow_by_subpath(
    client: httpx.AsyncClient,
    endpoint: str,
    repo_id: str,
    revision: str,
    *,
    root: str | None,
    subpath: str | None,
    headers: dict[str, str] | None,
    label: str,
) -> list[ModelScopeFile] | None:
    """目录拆不动时，用调用方给的子路径直接列那一段——按它下载本来就不需要别的文件。

    返回 None 表示没有可用的收窄条件（没给子路径、或子路径不在这个拆不动的目录里），
    由调用方报错。
    """
    target = (subpath or "").strip("/")
    if not target:
        return None
    if root and not (target == root or target.startswith(root + "/")):
        return None
    # 先按目录直接列 subpath 自己
    data = await fetch_repo_files(client, endpoint, repo_id, revision, root=target, headers=headers, label=label)
    if file_entries_missing(data):
        return None
    if not listing_may_be_truncated(data):
        files = extract_modelscope_files(data)
        if files:
            log.info(
                "ModelScope 仓库 %s 目录 %s 拆不动，改用子路径 %s 收窄清单（%d 个文件）",
                label,
                root or "/",
                target,
                len(files),
            )
            return files

    # subpath 指向单个文件时 ``Root`` 只认目录，会回空列表：改列父目录再挑回来
    parent = target.rsplit("/", 1)[0] if "/" in target else ""
    if parent == target:
        return None
    data = await fetch_repo_files(
        client, endpoint, repo_id, revision, root=parent or None, headers=headers, label=label
    )
    if file_entries_missing(data) or listing_may_be_truncated(data):
        return None
    files = [
        item for item in extract_modelscope_files(data) if item.path == target or item.path.startswith(target + "/")
    ]
    if not files:
        return None
    log.info(
        "ModelScope 仓库 %s 目录 %s 拆不动，改用子路径 %s 收窄清单（%d 个文件）",
        label,
        root or "/",
        target,
        len(files),
    )
    return files
