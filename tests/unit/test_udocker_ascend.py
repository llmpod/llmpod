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
    return run


def test_ascend_dual_chip_reverse_order(smi):
    collector = ascend.AscendCollector()
    assert collector.is_available()
    first, second = collector.collect()
    assert smi.call_count == 1 and smi.call_args.args[0] == ["npu-smi", "info"]
    assert smi.call_args.kwargs["timeout"] > 0
    assert first.uuid != second.uuid
    assert [first.index, second.index] == [0, 1]
    assert first.vendor == "ascend" and first.arch == "cann" and first.name == "Ascend910"
    assert first.driver_version == "25.5.5"
    assert first.total_vram_gb == second.total_vram_gb == 64
    assert (first.used_vram_gb, first.memory_utilization, first.temperature, first.power_draw_w) == (2.81, 4.4, 53, 0)
    assert (second.used_vram_gb, second.memory_utilization, second.temperature, second.power_draw_w) == (
        3.08,
        4.8,
        51,
        174.3,
    )
    smi.return_value.stdout = SMI.replace("2875 / 65536", "4096 / 65536")
    refreshed = collector.collect()
    assert smi.call_count == 2 and refreshed[0].used_vram_gb == 4
    assert refreshed[0].uuid == first.uuid


def test_filter_visible_devices(smi, monkeypatch):
    monkeypatch.setenv("ASCEND_RT_VISIBLE_DEVICES", "1")
    (gpu,) = ascend.AscendCollector().collect()
    assert gpu.index == 0 and gpu.temperature == 51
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
