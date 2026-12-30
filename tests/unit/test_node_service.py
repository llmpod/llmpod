"""node_service 单元测试：sync_gpus 对脏数据的健壮性。

arch 缺失的 GPU 不应中断整个节点注册——跳过+告警，其余 GPU 照常 upsert。
（断开真实 DB：最小桩 session，仅承接 execute/add/flush。）
"""

from __future__ import annotations

import pytest

from llmpod.tunnel.schemas.system import GpuInfo, NodeReport


class _FakeResult:
    def __init__(self, rows=()):
        self._rows = list(rows)

    def scalar_one_or_none(self):
        return None  # 全部走 insert 分支

    def scalars(self):
        return list(self._rows)  # 无既有行 → 全走 insert；传入行 → 走更新/回收分支


class _FakeSession:
    def __init__(self, rows=()) -> None:
        self.added: list = []
        self._rows = rows

    async def execute(self, stmt):
        return _FakeResult(self._rows)

    def add(self, obj):
        self.added.append(obj)

    async def flush(self):
        pass


async def test_sync_gpus_skips_gpu_missing_arch():
    """arch 缺失 → 跳过该卡，不抛异常、不阻断其余 GPU。"""
    from llmpod.apps.manager.nodes.registration import sync_gpus

    db = _FakeSession()
    await sync_gpus(
        "node-1",
        [
            GpuInfo(uuid="bad-no-arch", index=0, name="Weird"),  # 应被跳过
            GpuInfo(uuid="good", index=0, arch="nvidia", name="A100", total_vram_gb=40),
        ],
        db,
    )

    assert len(db.added) == 1
    g = db.added[0]
    assert g.uuid == "good"
    assert g.arch == "nvidia"
    assert g.node_id == "node-1"


async def test_sync_gpus_all_bad_does_not_raise():
    """所有 GPU 都缺 arch → 一个都不入库，但不抛异常（不阻断 on_hello 发 ack）。"""
    from llmpod.apps.manager.nodes.registration import sync_gpus

    db = _FakeSession()
    await sync_gpus(
        "node-2",
        [
            GpuInfo(uuid="a", index=0, name="x"),
            GpuInfo(uuid="b", index=0, name="x"),
            GpuInfo(uuid="c", index=0, name="x"),
        ],
        db,
    )
    assert db.added == []


async def test_sync_gpus_writes_amd_render_node_and_hip_index():
    """AMD 卡：渲染节点与 HIP 序号随 soc_model 一并进扩展槽（覆盖写不丢键）。"""
    from llmpod.apps.manager.nodes.registration import sync_gpus

    db = _FakeSession()
    await sync_gpus(
        "node-3",
        [
            GpuInfo(
                uuid="amd-card",
                index=0,
                name="AMD Radeon AI PRO R9700",
                vendor="amd",
                arch="rocm",
                soc_model="gfx1201",
                render_node="/dev/dri/renderD129",
                hip_index=0,
                total_vram_gb=31.86,
            )
        ],
        db,
    )

    assert len(db.added) == 1
    assert db.added[0].spec == {
        "soc_model": "gfx1201",
        "render_node": "/dev/dri/renderD129",
        "hip_index": 0,
    }


async def test_sync_gpus_skips_empty_soc_model():
    """芯片名取不到时昇腾上报空串：扩展槽不落无意义的键（空串与 None 同待遇）。"""
    from llmpod.apps.manager.nodes.registration import sync_gpus

    db = _FakeSession()
    await sync_gpus(
        "node-3",
        [GpuInfo(uuid="npu-x", index=0, name="", vendor="ascend", arch="cann", soc_model="", total_vram_gb=64.0)],
        db,
    )

    assert db.added[0].spec == {}


async def test_sync_gpus_empty_driver_version_lands_null():
    """驱动版本采不到（空串）落 NULL 而非空串：前端 `?? '未安装'` 只兜 null，空串会渲染成空白。"""
    from llmpod.apps.manager.nodes.registration import sync_gpus

    db = _FakeSession()
    await sync_gpus(
        "node-4",
        [
            GpuInfo(uuid="amd-a", index=0, name="AMD", vendor="amd", arch="rocm"),
            GpuInfo(uuid="nv-b", index=1, name="A100", vendor="nvidia", arch="nvidia", driver_version="550.127.05"),
        ],
        db,
    )

    by_uuid = {g.uuid: g for g in db.added}
    assert by_uuid["amd-a"].driver_version is None
    assert by_uuid["nv-b"].driver_version == "550.127.05"


async def test_sync_gpus_update_normalizes_legacy_empty_driver():
    """更新分支归一：新值非空覆写；新值为空保留旧非空值；新旧皆空串的存量行清成 NULL（重连自愈）。"""
    from llmpod.apps.manager.nodes.registration import sync_gpus

    legacy_empty = _ExistingGpu("amd-legacy", driver_version="")
    healthy = _ExistingGpu("nv-570", driver_version="570.86")
    db = _FakeSession(rows=[legacy_empty, healthy])
    await sync_gpus(
        "node-x",
        [
            GpuInfo(uuid="amd-legacy", index=0, name="AMD", vendor="amd", arch="rocm"),
            GpuInfo(uuid="nv-570", index=1, name="A100", vendor="nvidia", arch="nvidia"),
        ],
        db,
    )

    assert legacy_empty.driver_version is None  # 旧空串 + 新空串 → NULL
    assert healthy.driver_version == "570.86"  # 新空不覆盖旧非空


async def test_sync_gpus_update_overwrites_driver_with_new_value():
    """新上报的驱动版本非空时覆写旧值（驱动升级随 $hello 全量同步生效）。"""
    from llmpod.apps.manager.nodes.registration import sync_gpus

    upgraded = _ExistingGpu("nv-old", driver_version="535.104")
    db = _FakeSession(rows=[upgraded])
    await sync_gpus(
        "node-x",
        [GpuInfo(uuid="nv-old", index=0, name="A100", vendor="nvidia", arch="nvidia", driver_version="550.127.05")],
        db,
    )

    assert upgraded.driver_version == "550.127.05"


@pytest.mark.parametrize("status", ["maintenance", "drained"])
async def test_tunnel_maintenance_survives_control_reconnect(status):
    from llmpod.models.node import Node
    from llmpod.apps.manager.nodes.registration import mark_node_offline, register_node
    from tests.integration._fakes import FakeSession

    db = FakeSession()
    node = db.preload(Node(id="n1", cluster_id=1, hostname="h", ip="1", status=status, network_mode="tunnel"))
    await mark_node_offline(node.id, db)
    assert node.status == status
    report = NodeReport(hostname="h", ip="1")
    await register_node(node.id, 1, report, db)
    assert report.network_mode == "tunnel"
    assert node.status == status


def test_control_and_tunnel_capability_are_independent_of_node_status(monkeypatch):
    from llmpod.models.node import Node
    from llmpod.apps.webserver.services.node_service import enrich_nodes_runtime
    from llmpod.tunnel.core.hub import Hub
    from llmpod.tunnel.schemas.system import TUNNEL_VERSION_ERROR

    hub = Hub()
    monkeypatch.setattr("llmpod.apps.manager.app.node_hub", hub)
    node = Node(id="n1", cluster_id=1, hostname="h", ip="1", status="maintenance", network_mode="tunnel")
    hub.register(node.id, object(), NodeReport(network_mode="tunnel"))
    enrich_nodes_runtime([node])
    assert node.control_online is True
    assert node.tunnel_error == TUNNEL_VERSION_ERROR
    hub.remove(node.id)
    enrich_nodes_runtime([node])
    assert node.control_online is False
    assert node.tunnel_error is None


def test_enrich_nodes_runtime_merges_buffers(monkeypatch):
    """在线节点：从 system_buffer + gpu_buffer 聚合出 runtime 摘要；离线节点为 None。"""
    from llmpod.apps.manager.buffers import GpuStatusBuffer, SystemStatusBuffer
    from llmpod.models.node import Node
    from llmpod.apps.webserver.services.node_service import enrich_nodes_runtime

    sys_buf = SystemStatusBuffer()
    sys_buf.update(
        "n1",
        NodeReport(
            hostname="h1",
            ip="1.2.3.4",
            cpu_percent=33.3,
            memory_used_gb=16.0,
            memory_percent=50.0,
            disk_total_gb=500.0,
            disk_used_gb=100.0,
            disk_percent=20.0,
        ),
    )
    gpu_buf = GpuStatusBuffer()
    gpu_buf.update(
        "n1",
        [
            GpuInfo(
                uuid="g1", index=0, name="A100", arch="nvidia", utilization=80.0, used_vram_gb=30.0, total_vram_gb=40.0
            ),
            GpuInfo(
                uuid="g2", index=1, name="A100", arch="nvidia", utilization=60.0, used_vram_gb=20.0, total_vram_gb=40.0
            ),
        ],
    )
    monkeypatch.setattr("llmpod.apps.manager.app.gpu_buffer", gpu_buf)
    monkeypatch.setattr("llmpod.apps.manager.app.system_buffer", sys_buf)

    nodes = [
        Node(id="n1", cluster_id=1, hostname="h1", ip="1.2.3.4"),
        Node(id="offline", cluster_id=1, hostname="h2", ip="1.2.3.5"),
    ]
    enrich_nodes_runtime(nodes)

    rt = nodes[0].runtime
    assert rt["cpu_percent"] == 33.3
    assert rt["memory_used_gb"] == 16.0
    assert rt["memory_percent"] == 50.0
    assert rt["disk_total_gb"] == 500.0
    assert rt["disk_percent"] == 20.0
    assert rt["gpu_count"] == 2
    assert rt["gpu_utilization"] == 70.0  # (80 + 60) / 2
    assert rt["used_vram_gb"] == 50.0  # 30 + 20
    assert rt["total_vram_gb"] == 80.0  # 40 + 40
    assert nodes[1].runtime is None


def test_enrich_nodes_runtime_buffers_none(monkeypatch):
    """Manager 缓冲未初始化（None）→ 不抛异常，runtime 全为 None。"""
    from llmpod.models.node import Node
    from llmpod.apps.webserver.services.node_service import enrich_nodes_runtime

    monkeypatch.setattr("llmpod.apps.manager.app.gpu_buffer", None)
    monkeypatch.setattr("llmpod.apps.manager.app.system_buffer", None)

    nodes = [Node(id="n1", cluster_id=1, hostname="h1", ip="1.2.3.4")]
    enrich_nodes_runtime(nodes)
    assert nodes[0].runtime is None


def test_enrich_gpus_runtime_merges_buffer(monkeypatch):
    """缓冲有该卡 → 回填实时指标摘要（含 round 精度）；无该卡数据 → runtime=None。"""
    from llmpod.apps.manager.buffers import GpuStatusBuffer
    from llmpod.apps.manager.nodes.models import Gpu
    from llmpod.apps.webserver.services.node_service import enrich_gpus_runtime

    gpu_buf = GpuStatusBuffer()
    gpu_buf.update(
        "n1",
        [
            GpuInfo(
                uuid="g1",
                index=0,
                name="A100",
                arch="nvidia",
                utilization=80.44,
                used_vram_gb=30.516,
                total_vram_gb=40.0,
                memory_utilization=76.34,
                temperature=65,
                fan_speed=70,
                power_draw_w=250.44,
                power_limit_w=300.0,
                sm_clock_mhz=1410,
                mem_clock_mhz=1215,
                process_count=2,
            ),
        ],
    )
    monkeypatch.setattr("llmpod.apps.manager.app.gpu_buffer", gpu_buf)

    gpus = [
        Gpu(id=1, uuid="g1", node_id="n1", index=0, name="A100", arch="nvidia", total_vram_gb=40.0, status="online"),
        Gpu(
            id=2,
            uuid="g-missing",
            node_id="n1",
            index=1,
            name="A100",
            arch="nvidia",
            total_vram_gb=40.0,
            status="offline",
        ),
    ]
    enrich_gpus_runtime(gpus)

    rt = gpus[0].runtime
    assert rt.used_vram_gb == 30.52  # round(x, 2)
    assert rt.memory_utilization == 76.3  # round(x, 1)
    assert rt.utilization == 80.4
    assert rt.temperature == 65
    assert rt.fan_speed == 70
    assert rt.power_draw_w == 250.4
    assert rt.power_limit_w == 300.0
    assert rt.sm_clock_mhz == 1410
    assert rt.mem_clock_mhz == 1215
    assert rt.process_count == 2
    assert gpus[1].runtime is None  # 缓冲无该卡


def test_enrich_gpus_runtime_buffers_none(monkeypatch):
    """Manager 缓冲未初始化（None）→ 不抛异常，runtime 全为 None。"""
    from llmpod.apps.manager.nodes.models import Gpu
    from llmpod.apps.webserver.services.node_service import enrich_gpus_runtime

    monkeypatch.setattr("llmpod.apps.manager.app.gpu_buffer", None)

    gpus = [
        Gpu(id=1, uuid="g1", node_id="n1", index=0, name="A100", arch="nvidia", total_vram_gb=40.0, status="online")
    ]
    enrich_gpus_runtime(gpus)
    assert gpus[0].runtime is None


class _ExistingGpu:
    """已落库的 GPU 行桩（sync_gpus 的更新/回收分支用）。"""

    def __init__(self, uuid, node_id="node-x", status="online", spec=None, driver_version=None):
        self.uuid = uuid
        self.node_id = node_id
        self.status = status
        self.spec = spec or {}
        self.index = 0
        self.arch = "rocm"
        self.name = "AMD Radeon AI PRO R9700"
        self.total_vram_gb = 31.86
        self.driver_version = driver_version


async def test_sync_gpus_retires_card_that_stopped_reporting():
    """本次上报里消失的卡要置离线，否则它会带着旧渲染节点继续被调度。

    采集器遇到 KFD 歧义会整张卡不报；若库里那行仍是 ONLINE，调度就会拿旧的
    render_node 注入容器——正是歧义检测要防的「错卡」换了个发生位置。
    """
    from llmpod.apps.manager.nodes.registration import sync_gpus

    stale = _ExistingGpu("card-dropped", spec={"render_node": "/dev/dri/renderD129", "hip_index": 0})
    db = _FakeSession(rows=[stale])

    await sync_gpus("node-x", [GpuInfo(uuid="card-kept", index=0, name="AMD", vendor="amd", arch="rocm")], db)

    assert stale.status == "offline"


async def test_sync_ascend_reordered_device_zero():
    from llmpod.apps.manager.nodes.registration import sync_gpus

    gpu = _ExistingGpu("board-chip1", driver_version="25.5.5")
    gpu.index = 1
    await sync_gpus(
        "node-x", [GpuInfo(uuid=gpu.uuid, index=0, arch="cann", name="910C", ascend_phy_id=0)], _FakeSession(rows=[gpu])
    )
    assert gpu.index == 0 and gpu.spec["ascend_phy_id"] == 0


def test_runtime_skips_enrichment_if_manager_unavailable(monkeypatch):
    """独立导入 WebServer 时，Manager 模块不可用不应清除已有字段。"""
    import sys
    from types import SimpleNamespace

    from llmpod.apps.webserver.services.node_service import enrich_gpus_runtime, enrich_nodes_runtime

    monkeypatch.setitem(sys.modules, "llmpod.apps.manager.app", None)
    node = SimpleNamespace(id="n1", network_mode="direct", runtime={"gpu_count": 1})
    gpu = SimpleNamespace(node_id="n1", uuid="g1", runtime={"temperature": 55})
    enrich_nodes_runtime([node])
    enrich_gpus_runtime([gpu])
    assert node.runtime == {"gpu_count": 1}
    assert gpu.runtime == {"temperature": 55}
