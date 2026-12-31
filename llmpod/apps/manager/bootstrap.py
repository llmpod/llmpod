"""Manager 启动引导：node hello/heartbeat/close 回调 + GPU 过期恢复 + 升级联动。"""

from __future__ import annotations

import hmac
import logging
import time
from collections.abc import Mapping
from contextlib import AsyncExitStack

import llmpod
from llmpod.apps.manager import app as manager_app_mod
from llmpod.apps.manager.dispatch import send_node_upgrade
from llmpod.apps.manager.node_addr import resolve_node_ip
from llmpod.config.settings import settings as global_settings
from llmpod.core.exceptions import ConfigError
from llmpod.core.node_auth import NodeAdmission, authenticate_node_headers
from llmpod.db import get_db_context
from llmpod.models.node import Node
from llmpod.apps.manager.deployment import ascend_inventory
from llmpod.apps.manager import node_upgrade_service
from llmpod.core.advertise import tunnel_url
from llmpod.services.cluster_access import validate_cluster
from llmpod.apps.manager.nodes.decommission import node_tombstone_hit
from llmpod.apps.manager.nodes.registration import (
    register_node,
    sync_gpus,
    mark_node_offline,
    touch_node_heartbeat,
)
from llmpod.apps.manager.nodehub import NodeHub
from llmpod.tunnel.core.rpc_channel import RpcChannel
from llmpod.tunnel.core.registry import ServiceRegistry
from llmpod.tunnel.schemas import NodeReport
from llmpod.tunnel.schemas.system import (
    DATA_TUNNEL_VERSION,
    REGISTER_NACK_DECOMMISSIONED,
    TUNNEL_VERSION_ERROR,
    GpuInfo,
)
from llmpod.core.tokens.bootstrap import bootstrap_signing_key, verify_bootstrap_token

log = logging.getLogger("llmpod.apps.manager.bootstrap")


async def authenticate_upgrade(headers: Mapping[str, str], lifespan) -> NodeAdmission | None:
    """控制通道允许持引导令牌首次登记，重连时核对已有节点。"""
    admission = authenticate_node_headers(headers, lifespan.node_token)
    if admission is None:
        return None
    node_id, cluster_id, _, bootstrap_token = admission
    if node_id:
        async with get_db_context() as db:
            node = await db.get(Node, node_id)
            if node is None or node.cluster_id != cluster_id or await node_tombstone_hit(node_id):
                return None
    elif not verify_bootstrap_token(
        bootstrap_signing_key(lifespan.settings or global_settings), bootstrap_token, cluster_id
    ):
        return None
    return admission


async def _propose_upgrade(node_id: str, info: NodeReport) -> None:
    """注册和心跳共用，数据库或下发故障不阻断节点注册。"""
    if not info.version:
        return
    try:
        dispatched, _ = await send_node_upgrade(node_id, current_version=info.version)
        if dispatched:
            log.info("node %s 版本落后（%s < %s），已发送升级提议", node_id, info.version, llmpod.__version__)
    except Exception:
        log.warning("升级提议失败 node=%s", node_id, exc_info=True)


def _ascend_inventory(gpus: list[GpuInfo]):
    return {(g.uuid, g.index, g.ascend_phy_id) for g in gpus if g.arch == "cann"}


async def _sync_gpu_inventory(node_id: str, gpus: list[GpuInfo]) -> None:
    async with AsyncExitStack() as reservations, get_db_context() as db:
        moves = await ascend_inventory.reconcile_inventory(db, node_id, gpus)
        await sync_gpus(node_id, gpus, db)
        if moves:
            from llmpod.apps.manager.deployment.orchestrator import get_orchestrator

            # 先完成行锁和写入，再短暂持有预留锁，防止新卡可见时仍在旧 UUID 下计账。
            await db.flush()
            await reservations.enter_async_context(get_orchestrator().ledger.remap_reservations(moves))


def setup_callbacks(channel: RpcChannel, hub: NodeHub, lifespan):
    """将 LLMPod 特定的回调绑定到 RpcChannel 上。"""
    settings = lifespan.settings
    retry_inventory = False

    async def reject_recovery(node_id):
        log.warning("节点 %s 仍在线，拒绝复用身份", node_id)
        await channel.send_notification("$register_nack", {"reason": "原节点仍在线，请先停止原节点"})
        await channel.close()

    async def on_hello(params: dict):
        """Node $hello：校验共享令牌、首次引导令牌，再完成注册。"""
        nonlocal retry_inventory
        if getattr(channel, "_hello_complete", False):
            await channel.close()
            return
        node_id = params.get("node_id")
        token = params.get("token")
        cluster_id = params.get("cluster_id")
        info = NodeReport.model_validate(params.get("info") or {})

        if not lifespan.node_token or not hmac.compare_digest(lifespan.node_token, str(token or "")):
            await channel.close()
            return
        if not node_id:
            reason = None
            if not verify_bootstrap_token(
                bootstrap_signing_key(lifespan.settings or global_settings),
                str(params.get("bootstrap_token") or ""),
                int(cluster_id or 0),
                info.network_mode,
            ):
                reason = "引导令牌无效或接入模式不匹配，请使用新版节点镜像和原安装命令"
            elif info.network_mode == "tunnel" and not info.supports_data_tunnel:
                reason = TUNNEL_VERSION_ERROR
            if reason:
                log.warning("拒绝首次注册：%s", reason)
                await channel.send_notification("$register_nack", {"reason": reason})
                await channel.close()
                return

        # 1. 注销标记拦截：删除节点后残活/自清理失败的容器重连，在此终结
        # （注销标记读写见 nodes.decommission，Redis 不可用 fail-open）
        if node_id and await node_tombstone_hit(str(node_id)):
            log.warning("node_id=%s 命中注销标记，拒绝注册", node_id)
            try:
                await channel.send_notification("$register_nack", {"reason": REGISTER_NACK_DECOMMISSIONED})
            except Exception:
                pass
            await channel.close()
            return

        if node_id and params.get("recover") and hub.get(node_id) is not None:
            await reject_recovery(node_id)
            return

        # 2. 验证 cluster_id 必填且存在
        if not cluster_id:
            log.warning("cluster_id not provided, rejecting registration")
            await channel.close()
            return

        async with get_db_context() as db:
            if not await validate_cluster(cluster_id, db):
                log.warning("cluster_id=%s not found or inactive, rejecting", cluster_id)
                await channel.close()
                return

        # 3. 注册/更新节点（版本/ip 变迁在 register_node 内落审计）。地址选定
        # 不探活、不猜地址（口径见 node_addr 模块头）：显式配置 > 已存合法值
        # （沿用首次选定，重连不重协商）> 自报值（未显式固定收下+告警）。选定在
        # register_node 已加载的行上就地做，不多开一次 session 重读同一行。
        # 引擎 api_base 与多机 rendezvous 都消费 Node.ip——换址必须走操作者重新指定。
        async with get_db_context() as db:
            node_id, is_first = await register_node(node_id, cluster_id, info, db, resolve_ip=resolve_node_ip)
            await touch_node_heartbeat(node_id, db)

        # 4. 在 hub 中注册（info 统一存 NodeReport 实例，与 on_heartbeat 口径一致）。
        # **先 register 新 channel、再踢旧**：升级替换流程让「旧容器还活着 + 新容器注册」
        # 这个 duplicate 场景首次真实发生——若先踢旧，旧 channel 的 on_close 会因
        # hub 里仍是旧 channel 而误判 `node.channel is channel` 成立、把节点标 offline，
        # 覆盖刚由 register_node 写入的 online（引擎连续性：manager 视角节点全程不 offline）。
        # 同一连接只暴露绑定了鉴权节点的服务；在 node_id 放行入站调用前完成。
        from llmpod.apps.manager.services.task_ingest import ManagerTaskServiceImpl

        # 数据库操作期间另一条连接可能已完成恢复。检查到注册之间不能 await。
        old = hub.get(node_id)
        if old is not None and params.get("recover"):
            await reject_recovery(node_id)
            return
        registry = ServiceRegistry()
        registry.register(ManagerTaskServiceImpl(actor_node_id=node_id), "ManagerTaskService")
        channel.registry = registry
        channel.node_id = node_id
        channel._hello_complete = True
        live = hub.register(node_id, channel, info)
        if old is not None and old.channel is not channel:
            log.warning("node_id=%s duplicate connection, kicking old", node_id)
            await old.channel.close()
        log.info("Node online: %s (first=%s)", node_id, is_first)

        # 缺报时保留库存，下一帧即使明确上报空列表也要同步一次。
        if "gpus" not in info.model_fields_set:
            retry_inventory = True
        else:
            try:
                await _sync_gpu_inventory(node_id, info.gpus)
            except Exception as e:
                retry_inventory = bool(_ascend_inventory(info.gpus))
                log.error("sync_gpus failed for node %s (non-fatal; ack still sent): %s", node_id, e)

            gpu_buf = manager_app_mod.gpu_buffer
            if gpu_buf is not None:
                gpu_buf.update(node_id, info.gpus)

        # 6b. 初始化节点系统状态缓冲（实时 RAM，feasibility GGUF offload 用）
        sys_buf = manager_app_mod.system_buffer
        if sys_buf is not None:
            sys_buf.update(node_id, info)

        # 7. 发送 $register_ack，首次登记的 node_id 由 Manager 分配。
        ack_params: dict = {
            "node_id": node_id,
            "heartbeat_interval": settings.node_heartbeat_interval if settings else 10,
            "allowed_capabilities": info.capabilities,
        }
        # 重连时沿用已登记的模式。旧镜像仍需控制通道接收升级指令。
        data_url = None
        if info.network_mode == "tunnel":
            if not info.supports_data_tunnel:
                ack_params["tunnel_error"] = TUNNEL_VERSION_ERROR
            else:
                try:
                    data_url = tunnel_url(settings or global_settings)
                except ConfigError as exc:
                    ack_params["tunnel_error"] = str(exc)
            if "tunnel_error" in ack_params:
                live.tunnel_error = ack_params["tunnel_error"]
                log.warning("node=%s %s", node_id, live.tunnel_error)
        await channel.send_notification("$register_ack", ack_params)
        if data_url:
            await channel.send_notification(
                "$data_tunnel", dict(version=DATA_TUNNEL_VERSION, url=data_url, node_id=node_id)
            )

        if "udocker" not in info.capabilities and llmpod.__version__ in info.rollback_versions:
            try:
                async with get_db_context() as db:
                    await node_upgrade_service.record_rollback(db, node_id, info.version, llmpod.__version__)
                live.upgrade_rollback_recorded = True
            except Exception:
                log.warning("无法记录节点 %s 的回滚版本，将在心跳重试", node_id, exc_info=True)
        await _propose_upgrade(node_id, info)

    async def on_heartbeat(params: dict):
        """Node $heartbeat：更新 hub 信息 + GPU 状态缓冲。

        info 携带 CPU/内存/swap/disk/load 等运行时指标与 GPU 实时状态。
        高频字段写入内存缓冲（GpuStatusBuffer），DB 仅保存静态资产。
        """
        nonlocal retry_inventory
        node_id = channel.node_id
        if not node_id:
            return
        node = hub.get(node_id)
        raw_info = params.get("info") or {}
        info = NodeReport.model_validate(raw_info)
        if node:
            # hello 期选定的 ip 在本连接生命周期内保持：心跳不重选（避免全集群
            # 每 10s 查一遍库），地址沿用由断线重连的 $hello 查库实现。
            if node.info and node.info.ip:
                info.ip = node.info.ip
            if node.channel is not channel:
                return
            if node.info:
                if "gpus" not in raw_info:
                    info.gpus = node.info.gpus
                info.network_mode = node.info.network_mode
                info.engine_proxy_version = node.info.engine_proxy_version
                info.data_tunnel_version = node.info.data_tunnel_version
            node.last_heartbeat = time.time()
            node.info = info

        # 写 DB last_heartbeat_at（让该索引列活起来，DB 节点列表与内存口径一致）；
        # 心跳顺带落 version——升级追平后即使不重连，列表也立即翻新
        docker = node is not None and "udocker" not in info.capabilities
        rollback = docker and not node.upgrade_rollback_recorded and llmpod.__version__ in info.rollback_versions
        # 只有同一连接在注册后仍上报目标版本才核实成功，每次连接只需核对一次。
        confirm = docker and info.version and info.version == node.upgrade_check_version
        try:
            async with get_db_context() as db:
                await touch_node_heartbeat(node_id, db, version=info.version or None)
                if rollback:
                    await node_upgrade_service.record_rollback(db, node_id, info.version, llmpod.__version__)
                if confirm:
                    await node_upgrade_service.confirm_upgrade(db, node_id, info.version)
            if rollback:
                node.upgrade_rollback_recorded = True
            if confirm:
                node.upgrade_check_version = ""
        except Exception as e:
            log.debug("touch_node_heartbeat failed for %s: %s", node_id, e)

        # 昇腾驱动重载后 UUID 不变，挂载号仍可能发生变化。
        gpu_buf = manager_app_mod.gpu_buffer
        if gpu_buf is not None and "gpus" in raw_info:
            gpus = info.gpus
            new_uuids = {g.uuid for g in gpus if g.uuid}
            ascend = _ascend_inventory(gpus)
            previous = _ascend_inventory(gpu_buf.get(node_id))
            if retry_inventory or new_uuids != gpu_buf.gpu_uuids(node_id) or ascend != previous:
                # GPU 集合变化（热插拔/驱动重载）→ 写库，使新卡对调度可见
                try:
                    await _sync_gpu_inventory(node_id, gpus)
                    retry_inventory = False
                except Exception as e:
                    retry_inventory = retry_inventory or bool(ascend or previous)
                    log.warning("hot-plug sync_gpus for node %s failed: %s", node_id, e)
            gpu_buf.update(node_id, gpus)

        # 更新节点系统状态缓冲（实时 RAM）
        sys_buf = manager_app_mod.system_buffer
        if sys_buf is not None:
            sys_buf.update(node_id, info)

        await _propose_upgrade(node_id, info)

    async def on_close():
        """Node 断开连接：从 hub 中移除，标记为离线，清空 GPU 缓冲。

        （通道从 server _channels 的移除由 TunnelServer.serve_channel 无条件兜底，
        不依赖本回调——此处只做节点业务态清理。）
        """
        node_id = getattr(channel, "node_id", None)
        if not node_id:
            return
        node = hub.get(node_id)
        if node is not None and node.channel is channel:
            hub.remove(node_id)
            async with get_db_context() as db:
                await mark_node_offline(node_id, db)
            # 清空该节点的 GPU 实时状态缓冲
            gpu_buf = manager_app_mod.gpu_buffer
            if gpu_buf is not None:
                gpu_buf.remove_node(node_id)
            # 清空该节点的系统状态缓冲
            sys_buf = manager_app_mod.system_buffer
            if sys_buf is not None:
                sys_buf.remove_node(node_id)
            log.info("Node offline: %s", node_id)

    async def on_upgrade_result(params: dict):
        """Node $node_upgrade_result：升级结果落系统审计（admin 审计页可见）。

        身份只认通道：``channel.node_id`` 在 $hello 通过 token/注销标记/cluster 校验
        后才有值——通知绑定在通道建立时就生效，注册前的任意连接可发帧伪造节点
        身份刷审计，帧内自报的 node_id 不可信（不一致即丢弃）。best-effort 通道
        （成功路径老容器 rm -f 自己后通知可能未达；失败路径 WS 必在）；write_audit
        自身兜底不抛。审计的另一保险是 register_node 的 version 变迁检测
        （不依赖本通知送达）。
        """
        node_id = channel.node_id
        if not node_id:
            log.warning("upgrade_result 来自未注册通道，丢弃: %s", params)
            return
        claimed = str(params.get("node_id") or "")
        if claimed and claimed != node_id:
            log.warning("upgrade_result 帧内 node_id=%s 与通道 %s 不符，丢弃", claimed, node_id)
            return
        result = str(params.get("result") or "unknown")
        detail = {
            "result": result,
            "target_version": params.get("target_version"),
        }
        if params.get("error_class"):
            detail["error_class"] = params["error_class"]
        if params.get("detail"):
            detail["detail"] = str(params["detail"])[:300]
        live = hub.get(node_id)
        if live is not None and live.channel is channel:
            summary = "已升级并重新注册" if result == "success" else detail.get("detail", result)
            live.upgrade_message = f"{detail['target_version']} · {summary}"
            attempt = live.upgrade_attempt
            if attempt and attempt[0] == detail["target_version"]:
                target, attempt_id = attempt
                live.upgrade_attempt = None
                try:
                    async with get_db_context() as db:
                        await node_upgrade_service.record_upgrade_result(
                            db, node_id, target, attempt_id, result, str(params.get("error_class") or "")
                        )
                except Exception:
                    log.warning("保存升级回执失败，保留自动升级限制 node=%s", node_id, exc_info=True)
        from llmpod.services.audit_service import write_audit

        await write_audit(
            actor_type="system",
            action="upgrade",
            resource_type="node",
            resource_id=node_id,
            result="success" if result == "success" else "failed",
            detail=detail,
        )

    async def confirm_auto_upgrade(params: dict):
        if not getattr(channel, "node_id", None):
            return
        cfg = lifespan.settings or global_settings
        allowed = bool(cfg.node_auto_upgrade and llmpod.__version__ == params.get("target_version"))
        await channel.send_notification("$node_upgrade_confirm", {"request": params.get("request"), "allowed": allowed})

    # 绑定回调
    channel.on_hello = on_hello
    channel.on_heartbeat = on_heartbeat
    channel.on_close = on_close
    channel.on_notification("$node_upgrade_confirm", confirm_auto_upgrade)
    channel.on_notification("$node_upgrade_result", on_upgrade_result)
