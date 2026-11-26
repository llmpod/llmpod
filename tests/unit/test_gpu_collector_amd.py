"""AMD GPU 采集器（``gpu/amd.py``）测试。

用 tmp_path 伪造 sysfs 树，通过替换模块级路径常量注入；不依赖真实硬件，
也不调用任何宿主的厂商命令行。
"""

from __future__ import annotations

from pathlib import Path

import pytest

from llmpod.apps.node.collectors.gpu import amd as amd_mod

# 测试机实测值：0000:07:00.0，device 0x7551（RDNA4），gfx_target_version 120001
_PCI_SLOT = "0000:07:00.0"
_UNIQUE_ID = "9d471d6073cc951d"
_VRAM_TOTAL = 34208743424

# 内核日志实测格式（.28 真机，2026-11-26）
_DMESG_NEW = "[    9.238580] [drm] Initialized amdgpu 3.64.0 for 0000:07:00.0 on minor 0"
_DMESG_OLD = "[    2.345678] [drm] Initialized amdgpu 3.35.0 20150101 for 0000:06:00.0 on minor 0"


@pytest.fixture
def fake_sysfs(monkeypatch, tmp_path: Path):
    """把 drm/kfd 路径指到临时目录，返回造卡与造 KFD 节点的工厂。

    dmesg 文本注入与驱动版本缓存重置也在此处——每个用例独立起跑。
    """
    drm = tmp_path / "drm"
    kfd = tmp_path / "kfd" / "topology" / "nodes"
    sys_module = tmp_path / "sys-module"
    drm.mkdir()
    kfd.mkdir(parents=True)
    monkeypatch.setattr(amd_mod, "_DRM_CLASS_DIR", drm)
    monkeypatch.setattr(amd_mod, "_KFD_NODES_DIR", kfd)
    monkeypatch.setattr(amd_mod, "_SYS_MODULE_VERSION", sys_module / "amdgpu" / "version")
    monkeypatch.setattr(amd_mod, "_dmesg_text", lambda: "")
    monkeypatch.setattr(amd_mod, "_driver_version_cache", None)

    def add_card(
        card: str = "card0",
        *,
        vendor: str = "0x1002",
        device: str = "0x7551",
        slot: str = _PCI_SLOT,
        unique_id: str | None = _UNIQUE_ID,
        vram_total: int = _VRAM_TOTAL,
        vram_used: int = 59936768,
        busy: int = 0,
        temp_mc: int = 25000,
        power_uw: int = 1000000,
    ) -> Path:
        dev = drm / card / "device"
        dev.mkdir(parents=True)
        (dev / "vendor").write_text(f"{vendor}\n")
        (dev / "device").write_text(f"{device}\n")
        (dev / "uevent").write_text(f"DRIVER=amdgpu\nPCI_SLOT_NAME={slot}\n")
        if unique_id is not None:
            (dev / "unique_id").write_text(f"{unique_id}\n")
        (dev / "mem_info_vram_total").write_text(f"{vram_total}\n")
        (dev / "mem_info_vram_used").write_text(f"{vram_used}\n")
        (dev / "gpu_busy_percent").write_text(f"{busy}\n")
        hwmon = dev / "hwmon" / "hwmon0"
        hwmon.mkdir(parents=True)
        (hwmon / "name").write_text("amdgpu\n")
        (hwmon / "temp1_input").write_text(f"{temp_mc}\n")
        (hwmon / "power1_average").write_text(f"{power_uw}\n")
        return dev

    def add_kfd_node(
        node: str = "1",
        *,
        vendor_id: int = 0x1002,
        gfx_version: int = 120001,
        render_minor: int = 129,
        unique_id: int = 11333059287397995805,
        domain: int = 0,
        # 0x07<<8 | 0 —— 与 _PCI_SLOT 的 0000:07:00.0 对应（真机实测值）
        location_id: int = 1792,
    ) -> None:
        props = kfd / node
        props.mkdir(parents=True)
        (props / "properties").write_text(
            "\n".join(
                [
                    f"vendor_id {vendor_id}",
                    f"gfx_target_version {gfx_version}",
                    f"drm_render_minor {render_minor}",
                    f"unique_id {unique_id}",
                    f"domain {domain}",
                    f"location_id {location_id}",
                    "",
                ]
            )
        )

    return add_card, add_kfd_node


def test_single_card_fields(fake_sysfs):
    """单卡：sysfs 事实映射到 GpuInfo（含厂商、软件栈、架构标识、显存与散热指标）。"""
    add_card, add_kfd_node = fake_sysfs
    add_card()
    add_kfd_node()

    gpus = amd_mod.AmdCollector().collect()

    assert len(gpus) == 1
    gpu = gpus[0]
    assert gpu.uuid == _UNIQUE_ID
    assert gpu.index == 0
    assert gpu.name == "AMD Radeon AI PRO R9700"
    assert gpu.vendor == "amd"
    assert gpu.arch == "rocm"
    assert gpu.soc_model == "gfx1201"
    assert gpu.total_vram_gb == round(_VRAM_TOTAL / 1024**3, 2)
    assert gpu.used_vram_gb == round(59936768 / 1024**3, 2)
    assert gpu.temperature == 25
    assert gpu.power_draw_w == 1.0
    assert gpu.render_node == "/dev/dri/renderD129"
    assert gpu.hip_index == 0


def test_driver_version_from_dmesg_init_line(fake_sysfs, monkeypatch):
    """驱动版本取内核日志的 amdgpu 初始化行（AMD 版本号的唯一稳定来源）。"""
    add_card, add_kfd_node = fake_sysfs
    add_card()
    add_kfd_node()
    monkeypatch.setattr(amd_mod, "_dmesg_text", lambda: _DMESG_NEW)

    gpu = amd_mod.AmdCollector().collect()[0]

    assert gpu.driver_version == "3.64.0"


def test_driver_version_from_legacy_dmesg_line(fake_sysfs, monkeypatch):
    """老内核格式（版本号后跟日期）也能解析——正则匹配版本号本身而非其后 token。"""
    add_card, add_kfd_node = fake_sysfs
    add_card()
    add_kfd_node()
    monkeypatch.setattr(amd_mod, "_dmesg_text", lambda: _DMESG_OLD)

    gpu = amd_mod.AmdCollector().collect()[0]

    assert gpu.driver_version == "3.35.0"


def test_driver_version_shared_across_cards(fake_sysfs, monkeypatch):
    """多卡多行初始化日志：驱动版本系统级取一次，各卡同值。"""
    add_card, add_kfd_node = fake_sysfs
    add_card(card="card0", slot=_PCI_SLOT, unique_id="aaaa")
    add_card(card="card1", slot="0000:08:00.0", unique_id="bbbb")
    add_kfd_node(node="1", location_id=1792)
    add_kfd_node(node="2", location_id=2048)
    monkeypatch.setattr(
        amd_mod,
        "_dmesg_text",
        lambda: "\n".join([_DMESG_NEW, _DMESG_NEW.replace("07:00.0", "08:00.0")]),
    )

    gpus = amd_mod.AmdCollector().collect()

    assert [g.driver_version for g in gpus] == ["3.64.0", "3.64.0"]


def test_driver_version_sysfs_takes_priority(fake_sysfs, monkeypatch):
    """sysfs 导出 module version 时优先于 dmesg（更权威，且不受日志轮转影响）。"""
    add_card, add_kfd_node = fake_sysfs
    add_card()
    add_kfd_node()
    amd_mod._SYS_MODULE_VERSION.parent.mkdir(parents=True)
    amd_mod._SYS_MODULE_VERSION.write_text("7.2.1\n")
    monkeypatch.setattr(amd_mod, "_dmesg_text", lambda: _DMESG_NEW)

    gpu = amd_mod.AmdCollector().collect()[0]

    assert gpu.driver_version == "7.2.1"


def test_driver_version_empty_when_dmesg_unavailable(fake_sysfs, monkeypatch):
    """dmesg 不可读（非特权/轮转）时驱动版本留空，卡照常上报（字段级降级）。"""
    add_card, add_kfd_node = fake_sysfs
    add_card()
    add_kfd_node()
    monkeypatch.setattr(amd_mod, "_dmesg_text", lambda: "")

    gpus = amd_mod.AmdCollector().collect()

    assert len(gpus) == 1
    assert gpus[0].driver_version == ""


def test_driver_version_success_cached(fake_sysfs, monkeypatch):
    """解析成功后进程内缓存：同一开机周期内不再调 dmesg（驱动版本不变）。"""
    add_card, add_kfd_node = fake_sysfs
    add_card()
    add_kfd_node()
    calls = []
    monkeypatch.setattr(
        amd_mod, "_dmesg_text", lambda: (calls.append(1), _DMESG_NEW)[1]
    )

    amd_mod.AmdCollector().collect()
    amd_mod.AmdCollector().collect()

    assert len(calls) == 1


def test_driver_version_failure_not_cached(fake_sysfs, monkeypatch):
    """解析失败不缓存：dmesg 恢复可读后（如节点早于日志注入启动）下一轮能补上。"""
    add_card, add_kfd_node = fake_sysfs
    add_card()
    add_kfd_node()
    texts = ["", _DMESG_NEW]
    monkeypatch.setattr(amd_mod, "_dmesg_text", lambda: texts.pop(0))

    assert amd_mod.AmdCollector().collect()[0].driver_version == ""
    assert amd_mod.AmdCollector().collect()[0].driver_version == "3.64.0"


def test_dmesg_text_degrades_on_subprocess_errors(monkeypatch):
    """dmesg 二进制缺失（OSError）与非零退出（dmesg_restrict 拒读）都回落空串。"""
    import subprocess

    class _Proc:
        def __init__(self, returncode, stdout):
            self.returncode = returncode
            self.stdout = stdout

    monkeypatch.setattr(subprocess, "run", lambda *a, **kw: _Proc(1, ""))
    assert amd_mod._dmesg_text() == ""

    def _raise(*a, **kw):
        raise FileNotFoundError("dmesg")

    monkeypatch.setattr(subprocess, "run", _raise)
    assert amd_mod._dmesg_text() == ""


def test_missing_unique_id_drops_card(fake_sysfs):
    """读不到 unique_id 的卡整卡不上报。

    amd-<槽位> 占位拼不出 ROCm 认的 HIP UUID，留着它等于把一张无法按卡收窄
    （可能抢占同机其它部署的卡）的卡放进调度池——宁可整卡消失，也不带错身份上线。
    """
    add_card, add_kfd_node = fake_sysfs
    add_card(unique_id=None)
    add_kfd_node()

    assert amd_mod.AmdCollector().collect() == []


def test_missing_unique_id_drops_only_that_card(fake_sysfs):
    """缺 unique_id 只丢涉事的卡：同机另一张有 unique_id 的卡照常上报。"""
    add_card, add_kfd_node = fake_sysfs
    add_card(unique_id=None)
    add_card(card="card1", slot="0000:08:00.0")
    add_kfd_node(node="1", location_id=1792, render_minor=129)
    add_kfd_node(node="2", location_id=2048, render_minor=131)

    gpus = amd_mod.AmdCollector().collect()

    assert [g.uuid for g in gpus] == [_UNIQUE_ID]


def test_apu_without_dedicated_vram_not_reported(fake_sysfs):
    """专用显存为零的核显/APU 不作为算力卡上报（本期不做统一内存口径）。"""
    add_card, add_kfd_node = fake_sysfs
    add_card(vram_total=0, vram_used=0)
    add_kfd_node()

    assert amd_mod.AmdCollector().collect() == []


def test_cpu_node_in_kfd_topology_does_not_shift_hip_index(fake_sysfs):
    """KFD 0 号节点是 CPU 节点时，GPU 的 HIP 序号仍从 0 开始（不按目录名取）。"""
    add_card, add_kfd_node = fake_sysfs
    add_card()
    add_kfd_node(node="0", vendor_id=0, gfx_version=0, render_minor=0, domain=0, location_id=0)
    add_kfd_node(node="1")

    gpu = amd_mod.AmdCollector().collect()[0]

    assert gpu.hip_index == 0


def test_render_node_comes_from_kfd_not_card_number(fake_sysfs):
    """渲染节点号与内核 card 号不一致时，取 KFD 拓扑记录的次设备号。

    真机实测：virtio 占 card1→renderD128，AMD 卡是 card0→renderD129。这里让 KFD
    报 130，断言结果跟 KFD 走而不是跟 card 号（card0 → 会错当成 128）。
    """
    add_card, add_kfd_node = fake_sysfs
    add_card(card="card0")
    add_kfd_node(render_minor=130)

    gpu = amd_mod.AmdCollector().collect()[0]

    assert gpu.render_node == "/dev/dri/renderD130"


def test_ambiguous_kfd_location_drops_involved_cards(fake_sysfs):
    """两条 KFD 节点指向同一 PCI 位置时，涉及该位置的卡整张不上报。

    不排除的话，字典建表会静默取后写的那条：被覆盖的卡仍占一个 HIP 序号，却拿到
    另一张卡的渲染节点 —— 等于往容器里注入错卡。
    """
    add_card, add_kfd_node = fake_sysfs
    # 两张卡：0000:07:00.0（location 1792）与 0000:08:00.0（location 2048）
    add_card(card="card0", slot=_PCI_SLOT)
    add_card(card="card1", slot="0000:08:00.0", unique_id="aaaa1111")
    # KFD 侧：两个节点都报 location 1792（歧义），另有一个正常的 2048
    add_kfd_node(node="1", location_id=1792, render_minor=129)
    add_kfd_node(node="2", location_id=1792, render_minor=130)
    add_kfd_node(node="3", location_id=2048, render_minor=131, unique_id=2)

    gpus = amd_mod.AmdCollector().collect()

    # 歧义位置涉及的卡不上报；另一张正常上报
    assert [g.uuid for g in gpus] == ["aaaa1111"]
    # HIP 序号不因丢卡而重排：它按 KFD 节点枚举顺序分配，重排会让可见性变量指错
    assert gpus[0].hip_index == 2
    assert gpus[0].render_node == "/dev/dri/renderD131"


def test_single_field_failure_degrades_only_that_field(fake_sysfs):
    """温度文件损坏时只丢温度，显存与渲染节点照常上报（字段级降级）。"""
    add_card, add_kfd_node = fake_sysfs
    dev = add_card()
    (dev / "hwmon" / "hwmon0" / "temp1_input").write_text("not-a-number\n")
    add_kfd_node()

    gpu = amd_mod.AmdCollector().collect()[0]

    assert gpu.temperature == 0
    assert gpu.total_vram_gb > 0
    assert gpu.render_node == "/dev/dri/renderD129"


def test_non_amd_cards_are_skipped(fake_sysfs):
    """同机其它厂商的卡不进本采集器（virtio / NVIDIA 一律跳过）。"""
    add_card, add_kfd_node = fake_sysfs
    add_card(card="card1", vendor="0x1af4", device="0x1050")
    add_kfd_node()

    assert amd_mod.AmdCollector().collect() == []


def test_unmapped_device_id_falls_back_to_deterministic_name(fake_sysfs):
    """未收录的 PCI 设备号用「AMD GPU + 设备号」，不猜商用名。"""
    add_card, add_kfd_node = fake_sysfs
    add_card(device="0xdead")
    add_kfd_node()

    assert amd_mod.AmdCollector().collect()[0].name == "AMD GPU 0xdead"


def test_undecodable_gfx_version_left_empty(fake_sysfs):
    """架构版本不可解码时架构标识留空，而不是猜一个 gfx 串。"""
    add_card, add_kfd_node = fake_sysfs
    add_card()
    add_kfd_node(gfx_version=0)

    assert amd_mod.AmdCollector().collect()[0].soc_model is None


def test_ambiguous_log_names_readable_pci_slot(fake_sysfs, caplog):
    """歧义告警要带可读的 PCI 槽位——运维拿它去对 lspci，整数元组在机器上对不上。"""
    add_card, add_kfd_node = fake_sysfs
    add_card(card="card0", slot=_PCI_SLOT)
    add_kfd_node(node="1", location_id=1792, render_minor=129)
    add_kfd_node(node="2", location_id=1792, render_minor=130)

    with caplog.at_level("WARNING"):
        amd_mod.AmdCollector().collect()

    text = "\n".join(r.getMessage() for r in caplog.records)
    assert "07:00.0" in text


def test_missing_location_properties_does_not_trigger_ambiguity(fake_sysfs):
    """properties 缺 location 字段（回落 (0,0)）不算歧义——否则字段不全的机器整批丢卡。"""
    add_card, add_kfd_node = fake_sysfs
    add_card(card="card0", slot=_PCI_SLOT)
    add_card(card="card1", slot="0000:08:00.0", unique_id="bbbb2222")
    # 两个 KFD 节点都缺 domain/location_id → 键都是 (0, 0)
    add_kfd_node(node="1", domain=0, location_id=0, render_minor=129)
    add_kfd_node(node="2", domain=0, location_id=0, render_minor=130)

    gpus = amd_mod.AmdCollector().collect()

    # 两张卡都上报（它们匹配不上任何 KFD 节点，渲染节点留空，但不该因「歧义」被丢）
    assert len(gpus) == 2
