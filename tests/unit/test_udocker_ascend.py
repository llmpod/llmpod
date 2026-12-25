"""普通账号在平台容器内采集独立的昇腾逻辑设备。"""

import subprocess
from unittest.mock import Mock

import pytest

from llmpod.apps.node.collectors.gpu import ascend

# CANNLab 25.5.5。板卡 ID 4 下面是两个可分别运行推理的芯片。
SMI = """
+------------------------------------------------------------------------------------------------+
| npu-smi 25.5.5                   Version: 25.5.5                                               |
+---------------------------+---------------+----------------------------------------------------+
| NPU   Name                | Health        | Power(W)    Temp(C)           Hugepages-Usage(page)|
| Chip  Phy-ID              | Bus-Id        | AICore(%)   Memory-Usage(MB)  HBM-Usage(MB)        |
+===========================+===============+====================================================+
| 4     Ascend910           | OK            | 174.3       51                0    / 0             |
| 0     8                   | 0000:0A:00.0  | 0           0    / 0          3149 / 65536         |
+------------------------------------------------------------------------------------------------+
| 4     Ascend910           | OK            | -           53                0    / 0             |
| 1     9                   | 0000:0B:00.0  | 0           0    / 0          2875 / 65536         |
+===========================+===============+====================================================+
| NPU     Chip              | Process id    | Process name             | Process memory(MB)      |
| 4       1                 | 12345         | python3                  | 1024                    |
"""


MAPPING = """
NPU ID   Chip ID   Chip Logic ID   Chip Phy-ID   Chip Name
4        0         0               8             Ascend910
4        1         1               9             Ascend910
4        2         -               -             Mcu
"""


@pytest.fixture
def smi(monkeypatch):
    monkeypatch.setattr(ascend.settings, "deployer_type", "udocker")
    monkeypatch.setenv("ASCEND_VISIBLE_DEVICES", "9,8")
    monkeypatch.delenv("ASCEND_RT_VISIBLE_DEVICES", raising=False)
    monkeypatch.setattr(ascend, "device_nodes", lambda patterns: ["/dev/davinci8", "/dev/davinci9"])
    monkeypatch.setattr(ascend.os, "access", lambda path, flags: True)
    monkeypatch.setattr(ascend, "check_admin_container", lambda: pytest.fail("Docker-only check"))
    monkeypatch.setattr(ascend.dcmi, "init", lambda: pytest.fail("unexpected DCMI initialization"))
    run = Mock(return_value=subprocess.CompletedProcess([], 0, stdout=SMI))
    monkeypatch.setattr(ascend.subprocess, "run", run)
    ascend._chip_name.cache_clear()
    yield run
    ascend._chip_name.cache_clear()


def test_ascend_dual_chip_reverse_order(smi):
    def query(args, **kwargs):
        if args == ["npu-smi", "info"]:
            return subprocess.CompletedProcess(args, 0, stdout=SMI)
        assert args[:-1] == ["npu-smi", "info", "-t", "board", "-i", "4", "-c"]
        return subprocess.CompletedProcess(args, 0, stdout="  NPU Name   : 9362\n  Chip Name  : Ascend910")

    smi.side_effect = query
    collector = ascend.AscendCollector()
    assert collector.is_available()
    first, second = collector.collect()
    assert [call.args[0][-1] for call in smi.call_args_list] == ["info", "0", "1"]
    assert smi.call_args.kwargs["timeout"] > 0
    assert first.uuid != second.uuid
    assert [first.index, second.index] == [0, 1]
    assert first.vendor == "ascend" and first.arch == "cann" and first.name == "Ascend910_9362"
    assert first.soc_model == second.soc_model == "a3"
    assert first.driver_version == "25.5.5"
    assert first.total_vram_gb == second.total_vram_gb == 64
    assert (first.used_vram_gb, first.memory_utilization, first.temperature, first.power_draw_w) == (2.81, 4.4, 53, 0)
    assert (second.used_vram_gb, second.memory_utilization, second.temperature, second.power_draw_w) == (
        3.08,
        4.8,
        51,
        174.3,
    )
    smi.side_effect = None
    smi.return_value.stdout = SMI.replace("2875 / 65536", "4096 / 65536")
    refreshed = collector.collect()
    assert smi.call_count == 4 and refreshed[0].used_vram_gb == 4
    assert refreshed[0].uuid == first.uuid


def test_filter_visible_devices(smi, monkeypatch):
    monkeypatch.setenv("ASCEND_RT_VISIBLE_DEVICES", "1")
    smi.side_effect = lambda args, **kw: subprocess.CompletedProcess(
        args, 0, stdout=MAPPING if args[-1] == "-m" else SMI
    )
    (gpu,) = ascend.AscendCollector().collect()
    assert gpu.index == 0 and gpu.temperature == 53
    assert ascend.udocker_ascend_env([0])["ASCEND_RT_VISIBLE_DEVICES"] == "1"
    with pytest.raises(ValueError):
        ascend.udocker_ascend_env([1])
    monkeypatch.delenv("ASCEND_RT_VISIBLE_DEVICES")
    monkeypatch.delenv("ASCEND_VISIBLE_DEVICES")
    monkeypatch.setattr(ascend.os, "access", lambda path, flags: path.endswith("9"))
    (gpu,) = ascend.AscendCollector().collect()
    assert gpu.temperature == 53


@pytest.mark.parametrize("visible", ["8,19", "9,9", "bad", "-1", ""])
def test_invalid_allocation_does_not_expose_other_devices(smi, monkeypatch, visible):
    monkeypatch.setenv("ASCEND_VISIBLE_DEVICES", visible)
    assert not ascend.AscendCollector().probe_available()
    smi.assert_not_called()


@pytest.mark.parametrize(
    "failure",
    [FileNotFoundError(), subprocess.TimeoutExpired("npu-smi", 8), subprocess.CalledProcessError(1, "npu-smi")],
)
def test_unavailable_smi_can_retry(smi, failure):
    smi.side_effect = failure
    collector = ascend.AscendCollector()
    assert not collector.probe_available()
    smi.side_effect = None
    assert collector.probe_available()
    assert len(collector.collect()) == 2


def test_missing_chip_does_not_renumber_remaining_gpu(smi):
    smi.return_value.stdout = SMI.replace("2875 / 65536", "- / -")
    assert not ascend.AscendCollector().is_available()


def test_older_smi_single_memory_column(smi):
    smi.return_value.stdout = SMI.replace("Ascend910", "310P3").replace("0    / 0          3149 / 65536", "100 / 8192")
    first, second = ascend.AscendCollector().collect()
    assert second.total_vram_gb == 8 and first.soc_model == "310p"


def test_unresolved_910_does_not_guess_variant(smi):
    first, _ = ascend.AscendCollector().collect()
    assert first.name == "Ascend910" and first.soc_model == "ascend910"


@pytest.mark.parametrize("indices", [[0, 1], [1, 0]])
def test_reverse_platform_order_maps_selected_logical_ids(smi, indices):
    smi.return_value.stdout = MAPPING
    assert ascend.udocker_ascend_env(indices) == {
        "ASCEND_VISIBLE_DEVICES": "9,8",
        "ASCEND_RT_VISIBLE_DEVICES": "0,1",
    }


def test_runtime_sorts_only_selected_logical_ids_numerically(smi, monkeypatch):
    monkeypatch.setattr(ascend, "device_nodes", lambda patterns: ["/dev/davinci8", "/dev/davinci9", "/dev/davinci10"])
    monkeypatch.setenv("ASCEND_VISIBLE_DEVICES", "10,9,8")
    smi.return_value.stdout = MAPPING + "5 0 10 10 Ascend910\n"
    assert ascend.udocker_ascend_env([0, 1])["ASCEND_RT_VISIBLE_DEVICES"] == "1,10"


def test_reverse_platform_order_single_device_and_invalid_indices(smi):
    smi.return_value.stdout = MAPPING
    assert ascend.udocker_ascend_env([0])["ASCEND_RT_VISIBLE_DEVICES"] == "1"
    assert ascend.udocker_ascend_env([1])["ASCEND_RT_VISIBLE_DEVICES"] == "0"
    for indices in ([], [2], [-1], [0, 0]):
        with pytest.raises(ValueError):
            ascend.udocker_ascend_env(indices)


@pytest.mark.parametrize("output", ["", "4 0 0 8 Ascend910", MAPPING + "4 1 0 9 Ascend910"])
def test_invalid_mapping_blocks_launch(smi, output):
    smi.return_value.stdout = output
    with pytest.raises(ValueError):
        ascend.udocker_ascend_env([0])


def test_assignment_identity_survives_mapping_changes(smi, monkeypatch):
    monkeypatch.delenv("ASCEND_VISIBLE_DEVICES")
    monkeypatch.setattr(ascend.socket, "gethostname", lambda: "host")
    smi.return_value.stdout = MAPPING
    assert ascend.udocker_ascend_env([0], ["ascend-host-8"])["ASCEND_RT_VISIBLE_DEVICES"] == "0"
    monkeypatch.setattr(ascend.os, "access", lambda path, flags: path.endswith("9"))
    with pytest.raises(ValueError, match="UUID"):
        ascend.udocker_ascend_env([0], ["ascend-host-8"])
    monkeypatch.setattr(ascend.os, "access", lambda path, flags: True)
    monkeypatch.setenv("ASCEND_VISIBLE_DEVICES", "9,8")
    with pytest.raises(ValueError, match="UUID"):
        ascend.udocker_ascend_env([0, 1], ["ascend-host-8", "ascend-host-9"])
