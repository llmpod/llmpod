"""TTS 音色归属层（数据面）：平台 id / 引擎唯一名 / 三级解析 / Key 隔离。

omni 引擎的音色由注册端点保存——同名覆盖（默认策略 overwrite）、谁能连
引擎谁就能用/删全部音色、跨部署不可见。本模块在网关侧建立归属隔离
（归属维度 = API Key）：

- **平台音色 id**（``voice_`` + 12 hex）：注册时网关生成，调用方可见的稳定
  引用；
- **展示名**：调用方起的名字（注册时 strip + 小写归一——omni 引擎对音色名
  做小写归一，网关与其同口径；注册响应 {id, name} 双字段都给——id 给程序、
  name 给人看；调试控制台显示 name 提交 id）；
- **引擎唯一名**（``t{租户}k{key}`` + 6 位小写字母数字随机）：网关生成、转发时
  换名、**永不示出**；形似该形状的入参一律拒收（防真名泄漏被冒用——上游
  对无效 voice 的报错会带出引擎全部音色名清单，透传给调用方没关系：清单
  里的引擎名受本守卫保护不可用）。

speech 请求 ``voice`` 字段的三级解析（优先级即序）：
1. 本 Key 展示名（``(api_key_id, display_name)`` 查映射表命中）；
2. 平台 id（``platform_id`` 查表命中；命中但归属不符 → 拒）；
3. 引擎预置音色（vivian / ryan 等公共出厂音色，透传）。

本 Key 起的展示名遮蔽同名预置音色。网关自身查找失败统一回「音色不存在或
无权限」——不区分「不存在/无权限」，避免成为枚举探针。

解析读侧是进程内存缓存（两级索引：按 Key 的展示名表、平台 id 点查表）：
voice 是 speech 的必填入参，逐请求查 PG 是热路径上多余的同步往返；写方
（voices 注册/删除端点）与读方同进程，写后失效即下一请求生效，TTL 只兜
外部直改库的最终一致（60s）。
"""

from __future__ import annotations

import re
import secrets
import time
from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from llmpod.apps.proxyserver.snapshot import RouteTarget
from llmpod.apps.proxyserver.models.voice_mapping import VoiceMapping

# 平台 id 与引擎名的随机段长度（注册时生成；形状守卫按同形状识别）
_PLATFORM_ID_PREFIX = "voice_"
_PLATFORM_ID_RANDOM_CHARS = 12
_ENGINE_NAME_RANDOM_CHARS = 6
_ENGINE_NAME_RANDOM_ALPHABET = "abcdefghijklmnopqrstuvwxyz0123456789"

# 引擎名形状守卫：t + 数字租户段 + k + 数字 Key 段 + 随机串。形似该形状的入参
# 一律拒收——引擎真名永不示出，客户端不可能合法拿到它，出现在请求里只能是
# 猜测/泄漏，拒收杜绝冒用
_ENGINE_NAME_SHAPE = re.compile(r"^t\d+k\d+[a-z0-9]+$")


class VoiceError(Exception):
    """音色解析/归属失败（消息对外统一，不区分不存在/无权限）。"""


# 对外统一拒绝文案：查无此名 / 归属不符 / 形状拒收 / 删除校验失败全用它——
# 各出口必须同一字符串，任何一处改字都会让枚举探针区分出「存在与否」
VOICE_NOT_FOUND_MESSAGE = "voice not found or not permitted"


@dataclass(frozen=True)
class RegisteredVoice:
    """缓存注册时的引擎名与存储位置，避免在其他部署使用私有音色。"""

    api_key_id: int
    engine_name: str
    deployment_id: str | None
    endpoint_id: int | None

    @classmethod
    def from_row(cls, row: VoiceMapping) -> RegisteredVoice:
        return cls(row.api_key_id, row.engine_name, row.deployment_id, row.endpoint_id)

    def available_on(self, target: RouteTarget) -> bool:
        # 同一部署的其他副本未必拥有样本，外部端点的 deployment_id 也可能同为 NULL。
        return (
            self.endpoint_id is not None
            and target.endpoint_id == self.endpoint_id
            and target.deployment_id == self.deployment_id
        )


# ── 进程内存缓存（读侧三级解析的数据源）──────────────────────────────────
# 形态对齐 authn 的 Key 热缓存思路，但更简单：写读同进程（voices 端点写、
# speech 解析读），写后直接失效，Redis/轮询都不需要。TTL 兜底只覆盖
# 「绕过管理端点直改库」的旁路场景——那种改法本来就不受支持，60s 收敛足够。

_CACHE_TTL_SECONDS = 60.0
# api_key_id → (过期时刻, {display_name: RegisteredVoice})。空 dict 哨兵 = 该
# Key 查过且无任何音色（防「无音色 Key」逐请求回源）。键集 = 出现过的
# api_key_id，量受 Key 总数约束，有界
_key_names_cache: dict[int, tuple[float, dict[str, RegisteredVoice]]] = {}
# platform_id → (过期时刻, RegisteredVoice)。全局唯一键点查表；
# 只缓存正结果（负结果随随机探测无界涨内存，见 _platform_voice 注释）
_platform_id_cache: dict[str, tuple[float, RegisteredVoice]] = {}


def invalidate_voice_cache(api_key_id: int | None = None, *, platform_id: str | None = None) -> None:
    """写侧失效入口（voices 注册/删除后调用）：Key 名表与平台 id 表各按需清。

    两参数都可选：注册只清本 Key 名表（新行还没被读过，平台 id 表无痕迹）；
    删除两表都要清（名表少一行、平台 id 行整个消失）。不传参数 = 全清
    （进程内自检/测试用）。
    """
    if api_key_id is not None:
        _key_names_cache.pop(api_key_id, None)
    if platform_id is not None:
        _platform_id_cache.pop(platform_id, None)
    if api_key_id is None and platform_id is None:
        _key_names_cache.clear()
        _platform_id_cache.clear()


async def _key_voices(db: AsyncSession, api_key_id: int) -> dict[str, RegisteredVoice]:
    """本 Key 的 {展示名 → 注册音色}（缓存优先，miss 回源整 Key 重查回填）。"""
    now = time.monotonic()
    hit = _key_names_cache.get(api_key_id)
    if hit is not None and hit[0] > now:
        return hit[1]
    rows = list((await db.execute(select(VoiceMapping).where(VoiceMapping.api_key_id == api_key_id))).scalars())
    names = {row.display_name: RegisteredVoice.from_row(row) for row in rows}
    _key_names_cache[api_key_id] = (now + _CACHE_TTL_SECONDS, names)
    return names


async def _platform_voice(db: AsyncSession, platform_id: str) -> RegisteredVoice | None:
    """平台 id 点查注册音色（缓存优先），查无返回 None。

    只缓存正结果：查无不入缓存——随机 platform_id 探测是枚举攻击常态，
    负缓存按探测 id 无界涨内存；探测路径保持 PG 唯一索引点查（与无缓存
    时同代价），缓存只服务真实存在的 id（数量受注册量约束，有界）。
    """
    now = time.monotonic()
    hit = _platform_id_cache.get(platform_id)
    if hit is not None and hit[0] > now:
        return hit[1]
    rows = list((await db.execute(select(VoiceMapping).where(VoiceMapping.platform_id == platform_id))).scalars())
    if not rows:
        return None
    value = RegisteredVoice.from_row(rows[0])
    _platform_id_cache[platform_id] = (now + _CACHE_TTL_SECONDS, value)
    return value


def generate_platform_id() -> str:
    """平台音色 id：``voice_`` + 12 位 hex 随机。"""
    return _PLATFORM_ID_PREFIX + secrets.token_hex(_PLATFORM_ID_RANDOM_CHARS // 2)


def generate_engine_name(tenant_id: int | None, api_key_id: int) -> str:
    """引擎侧唯一名：``t{租户}k{key}`` + 6 位小写字母数字随机。

    租户段：平台直发 Key（tenant_id=None）用 0 占位——形状统一（守卫正则才好
    识别），归属仍按 api_key_id 判。
    """
    tenant = tenant_id if tenant_id is not None else 0
    random = "".join(secrets.choice(_ENGINE_NAME_RANDOM_ALPHABET) for _ in range(_ENGINE_NAME_RANDOM_CHARS))
    return f"t{tenant}k{api_key_id}{random}"


def looks_like_engine_name(name: str) -> bool:
    """入参是否形似引擎真名形状（拒收判据，防泄漏名被冒用）。"""
    return bool(_ENGINE_NAME_SHAPE.match(name))


def speech_voice_argument(body: dict) -> str | None:
    """speech 请求的音色入参 → 待解析值（``voice`` 主键 / ``speaker`` 别名，dict 形态取 id）。

    omni 归一化：``voice`` 接受字符串或 ``{"id": ...}``，``speaker`` 是同一
    字段的别名键名——三条路都要过归属解析，只认 str 形态的 ``voice`` 会留下
    ``speaker`` / dict 携带引擎真名直通上游的绕过口。返回 None 表示未携带
    （上游按缺省音色处理，网关不强制）。dict 无 id 或值非字符串属畸形，按
    VoiceError 拒（与解析失败同一出口，不透传畸形值）。
    """
    for key in ("voice", "speaker"):
        if key not in body:
            continue
        value = body[key]
        if isinstance(value, dict):
            # dict 形态取 id；无 id 的 dict 是畸形输入，按 VoiceError 拒
            # （与解析失败同一出口）——不透传畸形值给上游
            value = value.get("id")
            if value is None:
                raise VoiceError(VOICE_NOT_FOUND_MESSAGE)
        if value is None:
            continue
        if not isinstance(value, str):
            raise VoiceError(VOICE_NOT_FOUND_MESSAGE)
        return value
    return None


async def resolve_voice(db: AsyncSession, api_key_id: int, voice: str) -> RegisteredVoice | None:
    """speech 请求的 ``voice`` 字段 → 注册音色（三级解析）。

    命中返回引擎名和注册位置，预置音色返回 None 由调用方原样透传。形状守卫先拒（1/2 级之前——防猜名）。归属不符与查无
    此名都抛 :class:`VoiceError`（同一文案 ``voice not found or not
    permitted``，wire 上不区分「不存在/无权限」，防枚举探针）。

    读侧走进程内存缓存（见 ``_key_voices`` / ``_platform_voice``）：写方
    （voices 注册/删除端点）与本函数同进程，写后失效即下一请求生效；TTL
    只兜外部改库的最终一致。
    """
    if not isinstance(voice, str) or not voice:
        raise VoiceError(VOICE_NOT_FOUND_MESSAGE)
    # 形状守卫认归一化后的值：引擎对音色名做小写归一，泄漏名换个大小写
    # （T3K17ABC123）或首尾空格即可绕开区分大小写的正则、从三级透传出网，
    # 引擎侧再归一还原成真名——守卫必须先归一再判（与注册侧同序）
    needle = voice.strip().lower()
    if looks_like_engine_name(needle):
        raise VoiceError(VOICE_NOT_FOUND_MESSAGE)
    # 第一级：本 Key 的展示名（注册侧已 strip+小写归一，入参同口径归一后
    # 比对：大小写/首尾空格不同的写法命中同一音色——omni 对音色名本就小写
    # 归一；本 Key 起的展示名遮蔽同名预置音色）
    names = await _key_voices(db, api_key_id)
    registered = names.get(needle)
    if registered is not None:
        return registered
    # 第二级：平台 id（全局唯一）。命中但归属不符 → 拒（与「查无」同一文案，
    # 不向枚举者泄露 id 是否有效）。``voice_`` 前缀是平台命名空间：引擎预置
    # 音色不长这样，命名空间内查无即答不存在，不透传
    if voice.startswith(_PLATFORM_ID_PREFIX):
        hit = await _platform_voice(db, voice)
        if hit is not None:
            if hit.api_key_id != api_key_id:
                raise VoiceError(VOICE_NOT_FOUND_MESSAGE)
            return hit
        raise VoiceError(VOICE_NOT_FOUND_MESSAGE)
    # 三级：预置音色透传（vivian / ryan 等出厂音色，公共资源无归属概念）
    return None


def consent_placeholder(tenant_id: int | None, user_id: int | None) -> str:
    """consent 代填值（注册表单的授权标识字段，omni 只记录不校验）。

    格式：``llmpod:t{租户}:u{用户}:{unix时间戳}``——平台可凭前缀识别自
    家代填值与调用方真实 consent；时间戳留注册时刻。
    """
    tenant = tenant_id if tenant_id is not None else 0
    user = user_id if user_id is not None else 0
    return f"llmpod:t{tenant}:u{user}:{int(time.time())}"
