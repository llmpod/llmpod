"""LLMPod Tunnel: WebSocket RPC 通信层。

与框架无关的反向隧道 RPC 库（JSON-RPC 2.0 + 流式扩展）。
从 ws_tunnel 项目重构并嵌入 llmpod。

本包仅提供与框架无关的传输/协议原语（TunnelClient / TunnelServer /
RpcChannel / contract IDL / schemas）。Manager 端的业务语义封装
``NodeHub`` 位于 ``llmpod.apps.manager.nodehub``——tunnel 包刻意不含业务层。

Node 端注册 RPC 服务的示例（服务实例和连接参数由调用方提供）::

    from llmpod.tunnel.client import TunnelClient
    from llmpod.tunnel.core.registry import ServiceRegistry

    registry = ServiceRegistry()
    registry.register(node_service, "NodeService")
    client = TunnelClient(master_url, token=token, cluster_id=cluster_id, registry=registry)
    await client.run()

结构:
  client.py     - TunnelClient (Node 端入口, 无 FastAPI 依赖)
  core/         - 通用 RPC 核心 (registry/server/rpc_channel/hub)
  entity/       - 数据模型 (node_info/errors/protocol)
  util/         - 辅助 (transport/reflect)
  contract.py   - RPC 服务契约 (抽象 IDL) — 无业务实现
"""
