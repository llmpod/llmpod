"""Node 主入口：asyncio 事件循环 + 断线重连。

Node 进程：纯 asyncio，不使用 FastAPI，通过 WebSocket 客户端连接 Manager。
"""

from __future__ import annotations

import asyncio
from functools import partial
import logging
import os
from pathlib import Path

from llmpod.config.settings import settings
from llmpod.utils.async_cleanup import finish_cleanup
from llmpod.core.exceptions import ConfigError
from llmpod.core.logging import setup_logging
from llmpod.core.node_auth import read_node_token
from llmpod.tunnel.client import TunnelClient
from llmpod.tunnel.core.registry import ServiceRegistry
from llmpod.tunnel.schemas.cleanup import NodeCleanup, NodeCleanupReport, UninstallAck
from llmpod.utils.taskwatch import BackgroundTaskManager
from llmpod.apps.node.services.container import ContainerServiceImpl
from llmpod.apps.node.services.node import NodeServiceImpl
from llmpod.apps.node.deployers import make_deployer
from llmpod.apps.node.deployers.udocker import UDockerDeployer

log = logging.getLogger("llmpod.apps.node")


async def _finish_decommission(
    deployer: UDockerDeployer, store, id_path: Path, cleanup: NodeCleanup | None = None
) -> NodeCleanupReport | None:
    """A pending marker blocks reconnect and makes interrupted cleanup retryable."""
    from llmpod.core.docker_naming import LABEL_MANAGED, LABEL_NODE_ID

    pending = id_path.with_name("decommission-pending")
    node_id = pending.read_text().strip()
    if cleanup and cleanup.node_id != node_id:
        raise ValueError("清理请求与节点身份不一致")
    id_path.unlink(missing_ok=True)
    for instance in await deployer.list(label_filter=[f"{LABEL_MANAGED}=true"], all=True):
        owner = instance.labels.get(LABEL_NODE_ID)
        if not owner or owner != node_id:
            log.warning("跳过注销清理，请核查容器 %s 的节点标签 %s（本机 %s）", instance.name, owner or "缺失", node_id)
            continue
        await deployer.remove(instance.name, force=True)
    await store.init()
    try:
        await store.forget_node(node_id)
    finally:
        await store.close()
    report = None
    if os.environ.get("LLMPOD_NATIVE_LAUNCHER") == "1":
        from llmpod.apps.node.native.launcher import Installation
        from llmpod.apps.node.native.retire import cleanup_downloads, purge_installation, uninstall_programs

        install = Installation(Path(os.environ["LLMPOD_HOME"]))
        if id_path != install.data / "node_id" or Path(__file__).resolve() != install.src / "llmpod/apps/node/app.py":
            raise RuntimeError("节点身份或源码不属于当前安装目录")
        if cleanup is not None:
            report = await cleanup_downloads(install, deployer, cleanup)
        await asyncio.to_thread(uninstall_programs, install)
    completed = pending.replace(id_path.with_name("decommissioned"))
    completed.write_text("")
    if cleanup is not None and cleanup.purge and report is not None:
        await asyncio.to_thread(purge_installation, install, report)
    log.info("已注销节点 %s，%s。请使用新添加节点命令重新登记。", node_id, report or "保留模型和镜像层")
    return report


def _registration_credentials() -> tuple[Path, str]:
    # Node ID：首次注册时由 Manager 生成的 UUID，持久化到 node_id_file。
    # 优先级：环境变量 LLMPOD_NODE_ID > 本地文件 > 空（首次注册，等待 Manager 分配）
    id_path = Path(settings.node_id_file)
    if not settings.node_id:
        if id_path.exists():
            settings.node_id = id_path.read_text().strip()
            log.info("Reusing registered node_id from %s: %s", settings.node_id_file, settings.node_id)
        else:
            log.info("No registered node_id found, first registration, waiting for Manager $register_ack")

    # 验证 cluster_id 是否已设置（必填）
    if not settings.node_cluster_id:
        raise ConfigError("LLMPOD_NODE_CLUSTER_ID 未设置：须由引导脚本注入")

    token = read_node_token(settings)
    if not token:
        raise ConfigError("节点令牌缺失：请设置 LLMPOD_NODE_TOKEN 或创建 node_token 文件")
    return id_path, token


async def main():
    """Node 主入口函数。"""
    setup_logging(settings.log_level)
    log.info("Starting LLMPod Node...")
    id_path, token = _registration_credentials()

    # 初始化服务实现（容器操作委托 Deployer）
    deployer = make_deployer(settings)
    container_svc = ContainerServiceImpl(deployer)
    # node_id 经回调取 client.node_id（client 在下方构造；首启注册前为空，与 $hello 同口径）
    udocker = deployer if isinstance(deployer, UDockerDeployer) else None
    node_svc = NodeServiceImpl(settings, node_id_provider=lambda: client.node_id, udocker=udocker)

    # 注册本地服务，供 Manager 调用（按类名注册，wire 格式 ContainerService.deploy 等）
    registry = ServiceRegistry()
    registry.register(container_svc, "ContainerService")
    registry.register(node_svc, "NodeService")

    # Node 声明式任务编排（local_tasks 持久化 + NodeAgent + TaskService RPC）。
    # agent 的 client 绑定延迟到 client 构造后（attach_client），打破 registry↔client↔agent 环。
    # registry 注入共享 deployer：容器类任务（PULL_IMAGE/…）经它操作 runtime。
    from llmpod.apps.node.agent import NodeAgent, resume_node_after_upgrade
    from llmpod.apps.node.agent_store import TaskStore
    from llmpod.apps.node.executors import default_registry
    from llmpod.apps.node.services.task import TaskServiceImpl
    from llmpod.apps.node.upgrader import NodeUpgrader, UpgradeOutcome
    from llmpod.tunnel.schemas.system import REGISTER_NACK_DECOMMISSIONED

    task_store = TaskStore(settings.node_task_db)
    if udocker is not None:
        if id_path.with_name("decommission-pending").exists():
            await _finish_decommission(udocker, task_store, id_path)
            return
        if id_path.with_name("decommissioned").exists():
            log.warning("节点已注销，请使用新添加节点命令重新登记。")
            return

    from llmpod.apps.node.engine_proxy import EngineProxyService, ControlAdapter, DataLink

    engine_proxy = EngineProxyService(deployer, lambda: client.node_id, task_store)
    registry.register(ControlAdapter(engine_proxy), "EngineService")
    data_link = DataLink(engine_proxy, token=token, cluster_id=settings.node_cluster_id)
    node_agent = NodeAgent(task_store, default_registry(deployer))

    # 自升级执行器：维护回调挂 agent（取消任务 + 关/重开 sqlite）；结果经 live
    # channel 上报 $node_upgrade_result（best-effort；闭包延迟解析 client）
    async def _report_upgrade_result(outcome) -> None:
        ch = client.channel
        if ch is None:
            log.info("升级结果上报跳过（channel 离线）: %s", outcome.result)
            return
        await ch.send_notification("$node_upgrade_result", outcome.to_params(client.node_id))

    main_task = asyncio.current_task()
    switching = False

    def _switch():
        nonlocal switching
        switching = True
        main_task.cancel()

    native = None
    upgrader = None
    if udocker is None:
        upgrader = NodeUpgrader(
            settings,
            suspend=node_agent.suspend_for_upgrade,
            resume=partial(resume_node_after_upgrade, node_agent, data_link),
            drain_tunnel=data_link.suspend,
            report_result=_report_upgrade_result,
        )
    elif os.environ.get("LLMPOD_NATIVE_LAUNCHER") == "1":
        from llmpod.apps.node.native.upgrade import NativeUpgrader

        native = NativeUpgrader(settings, node_agent, _report_upgrade_result, _switch, data_link=data_link)

    async def _on_upgrade(params: dict) -> None:
        if decommissioned or checking_install.locked():
            return
        if upgrader is not None:
            await upgrader.handle_upgrade(params)
        elif native is not None:
            await native.handle_upgrade(params)
        else:
            await _report_upgrade_result(
                UpgradeOutcome(
                    "not_supported",
                    target_version=str(params.get("target_version") or ""),
                    detail="Python 安装的节点由外部进程管理器更新",
                )
            )

    decommissioned = False
    checking_install = asyncio.Lock()

    async def _on_decommission(params: dict) -> None:
        nonlocal decommissioned
        if decommissioned or checking_install.locked():
            return
        channel = client.channel
        request = params.get("request")

        async def acknowledge(ok: bool, report: NodeCleanupReport | None = None) -> None:
            if request and channel is not None and not channel.closed:
                ack = UninstallAck(cleaned=ok, cleanup=report)
                await channel.send_notification(
                    "$node_decommission_ack", {"request": request, **ack.model_dump(exclude_none=True)}
                )

        cleanup = None
        if "cleanup" in params:
            try:
                cleanup = NodeCleanup.model_validate(params["cleanup"])
                if not request or cleanup.node_id != client.node_id:
                    raise ValueError("清理请求缺少请求标识或节点身份不一致")
                if cleanup.purge and (not cleanup.images or cleanup.model_dirs is None):
                    raise ValueError("清理全部数据缺少模型或镜像授权")
                if node_agent.has_inflight_tasks or switching:
                    raise RuntimeError("仍有任务或升级正在执行，暂缓清理")
                if upgrader is None and native is None:
                    raise RuntimeError("当前节点不支持注销时清理数据")
            except (ValueError, RuntimeError):
                log.exception("清理请求检查失败，保留节点")
                await acknowledge(False)
                return
        if upgrader is not None:
            if cleanup is None:
                await data_link.suspend()
                await upgrader.self_destruct("decommission")
                return
            if (
                upgrader.busy
                or not os.environ.get("LLMPOD_NODE_CONTAINER_NAME")
                or not os.environ.get("LLMPOD_NODE_IMAGE")
            ):
                await acknowledge(False)
                return
            decommissioned = True
            try:
                await finish_cleanup(_retire_docker(cleanup, acknowledge))
            except Exception:
                log.exception("Docker 注销清理未完成")
                await acknowledge(False)
            finally:
                main_task.cancel()
            return
        if native is not None:
            from llmpod.apps.node.native.retire import check_installation

            try:
                async with checking_install:
                    await asyncio.to_thread(check_installation, native.install)
                    # 准备升级包时 busy 仍为 False，取消协程也停不下写暂存目录的下载线程。
                    staging = native.task is not None and not native.task.done()
                    if cleanup is not None and (node_agent.has_inflight_tasks or native.busy or staging):
                        raise RuntimeError("仍有任务或升级正在执行，暂缓清理")
                if switching:
                    await acknowledge(False)
                    return
            except Exception:
                log.exception("卸载前检查失败，保留节点")
                await acknowledge(False)
                return
        id_path.parent.mkdir(parents=True, exist_ok=True)
        id_path.with_name("decommission-pending").write_text(client.node_id)
        decommissioned = True
        try:
            # 保持控制连接直到程序清理完成。断连时也要完成已接受的本地注销。
            report = await finish_cleanup(_retire_native(cleanup))
            await acknowledge(True, report)
        except Exception:
            log.exception("udocker 注销清理未完成")
            await acknowledge(False)
        finally:
            main_task.cancel()

    async def _retire_docker(cleanup: NodeCleanup, acknowledge) -> None:
        from llmpod.apps.node.deployers.docker_cleanup import cleanup_docker_downloads

        await data_link.stop()
        await background_tasks.stop()
        await node_agent.suspend_for_upgrade()
        report = await cleanup_docker_downloads(cleanup)

        async def before_remove(sidecar_started: bool, volume: str) -> None:
            if not sidecar_started:
                report.warnings.append("容器清理任务未能启动，请检查节点上的推理容器和数据卷")
            if cleanup.purge and not volume:
                report.warnings.append("宿主机挂载的数据目录已保留")
            await acknowledge(True, report)

        await upgrader.self_destruct("decommission", before_remove=before_remove)

    async def _retire_native(cleanup: NodeCleanup | None) -> NodeCleanupReport | None:
        await data_link.stop()
        await background_tasks.stop()
        if native is not None:
            if native.task is not None:
                native.task.cancel()
                await asyncio.gather(native.task, return_exceptions=True)
            # A trial version must never roll back to the retired identity.
            native.install.pending.unlink(missing_ok=True)
            native.install.request.unlink(missing_ok=True)
            native.install.result.unlink(missing_ok=True)
        await node_agent.suspend_for_upgrade()
        return await _finish_decommission(udocker, task_store, id_path, cleanup)

    async def _confirm_upgrade(params: dict):
        if native is not None:
            await native.confirm(params)

    async def _ask_manager(params: dict):
        await client.channel.send_notification("$node_upgrade_confirm", params)

    if native is not None:
        native.ask_manager = _ask_manager

    async def _on_register_nack(params: dict) -> None:
        reason = str(params.get("reason") or "")
        if reason == REGISTER_NACK_DECOMMISSIONED:
            if upgrader is not None:
                await upgrader.self_destruct(f"register_nack: {reason}")
            else:
                # 注销标记仅允许清除旧身份，不能授权删除缓存。
                await _on_decommission({})
            return
        log.error("注册被拒：%s，稍后重连重试", reason)

    async def _on_registered(node_id: str) -> None:
        # $register_ack 后写 ready marker（每次注册都写；老容器的升级轮询据此判定）
        if native is not None:
            await native.registered(node_id)
        if upgrader is None:
            return
        upgrader.write_ready_marker(node_id)
        # 名字被升级接管者持有 → 残活前任自清理（残活 -old 防残活互踢，见 upgrader）
        await upgrader.retire_if_superseded()

    registry.register(
        TaskServiceImpl(
            node_agent,
            upgrade_busy=lambda: bool(
                decommissioned or checking_install.locked() or (upgrader and upgrader.busy) or (native and native.busy)
            ),
        ),
        "TaskService",
    )

    # 节点信息采集器：$hello/$heartbeat 携带的 info 由它产出（系统 + GPU + capabilities）
    from llmpod.apps.node.collectors import collect_node_info

    # 创建 Node 客户端（首次启动时 node_id 为空，Manager 通过 $register_ack 分配）
    client = TunnelClient(
        master_url=settings.node_manager_url,
        node_id=settings.node_id,
        cluster_id=settings.node_cluster_id,
        token=token,
        bootstrap_token=settings.node_bootstrap_token,
        registry=registry,
        node_id_file=settings.node_id_file,
        heartbeat_interval=settings.node_heartbeat_interval,
        reconnect_fast_interval=settings.node_reconnect_fast_interval,
        reconnect_slow_interval=settings.node_reconnect_slow_interval,
        reconnect_fast_window=settings.node_reconnect_fast_window,
        # info_collector：$hello/$heartbeat 的 info 由它产出（系统 + GPU +
        # capabilities；引擎 /metrics 按需走独立 RPC）
        network_mode=settings.node_network_mode,
        info_collector=collect_node_info,
        # manager 下发的升级/注销/注册拒绝通知 → upgrader（$register_nack：
        # 注销标记命中 → 自清理；token 失效 → 重连循环重试）
        notification_handlers={
            "$data_tunnel": data_link.configure,
            "$node_upgrade": _on_upgrade,
            "$node_upgrade_confirm": _confirm_upgrade,
            "$node_decommission": _on_decommission,
            "$register_nack": _on_register_nack,
        },
        # $register_ack 后写 ready marker（老容器的升级等就绪轮询据此判定）
        on_registered=_on_registered,
    )

    # 启动残留恢复：升级中断（断电/进程被杀）后重启，按落盘相位收敛。
    # 必须先于 task_store.init()——恢复可能用快照覆盖任务库文件，库已打开、
    # 连接入池后再原地覆盖，池内连接会对着被换掉的文件继续读写
    if upgrader is not None and await upgrader.recover_on_boot():
        log.info("升级残留已收敛，继续正常启动")
    await task_store.init()

    background_tasks = BackgroundTaskManager()
    try:
        # agent/monitor 与 Node 进程同生命周期；离线时仍自主运行。
        node_agent.attach_client(client)
        background_tasks.start(node_agent.run, name="node-agent")

        from llmpod.apps.node.manager_link import ManagerLink
        from llmpod.apps.node.monitor import ContainerLivenessMonitor

        monitor = ContainerLivenessMonitor(
            deployer,
            ManagerLink(client),
            scan_interval=settings.node_container_scan_interval,
        )
        background_tasks.start(monitor.run, name="container-monitor")

        # 连接到 Manager（内置分级重连策略；$heartbeat 携带状态信息）
        await client.run()
    except asyncio.CancelledError:
        if not decommissioned and not switching:
            raise
    except KeyboardInterrupt:
        log.info("Node shutting down...")
    finally:
        await data_link.stop()
        await engine_proxy.aclose()
        await background_tasks.stop()
        if not decommissioned and native is not None:
            await task_store.close()
    if switching and not decommissioned:
        from llmpod.apps.node.native.launcher import SWITCH

        raise SystemExit(SWITCH)


def run(entrypoint=main):
    """隧道节点的高频读写优先使用 uvloop，其他环境沿用 asyncio。"""
    if settings.node_network_mode == "tunnel":
        try:
            import uvloop
        except ImportError:
            pass
        else:
            asyncio.run(entrypoint(), loop_factory=uvloop.new_event_loop)
            return
    asyncio.run(entrypoint())


if __name__ == "__main__":
    run()
