"""镜像 catalog resolver + 列举端点 + 三层覆盖 单测。"""

from __future__ import annotations

import asyncio

import pytest

from llmpod.apps.manager.deployment import image_catalog
from llmpod.apps.manager.deployment.engine.base import merge_start_args
from llmpod.apps.manager.deployment.image_catalog import ImageEntry, resolve_images, list_entries


class TestResolve:
    def test_nvidia_picks_by_driver(self):
        # 2026-09-24 RTX 2080Ti 换驱实测阶梯：
        # ≥580 cu130 默认；575-579 cu129；570-574 cu128；550-569 cu124；525-549 cu121；<525 无解
        assert (
            image_catalog.pick_image(engine="vllm", arch="nvidia", driver_version="595.84")
            == "vllm/vllm-openai:v0.35.0"
        )
        assert (
            image_catalog.pick_image(engine="vllm", arch="nvidia", driver_version="575.51")
            == "vllm/vllm-openai:v0.27.1-cu129"
        )
        assert (
            image_catalog.pick_image(engine="vllm", arch="nvidia", driver_version="570.21") == "vllm/vllm-openai:v0.9.0"
        )
        assert (
            image_catalog.pick_image(engine="vllm", arch="nvidia", driver_version="550.16") == "vllm/vllm-openai:v0.8.5"
        )
        assert (
            image_catalog.pick_image(engine="vllm", arch="nvidia", driver_version="535.29") == "vllm/vllm-openai:v0.7.3"
        )
        # R4xx/5xx-早期（cu121 MVC 地板 525 以下）：官方 vLLM 无任何可用镜像 → 解析无命中
        assert image_catalog.pick_image(engine="vllm", arch="nvidia", driver_version="470.256.02") is None
        assert image_catalog.pick_image(engine="vllm", arch="nvidia", driver_version="520.61.05") is None

    def test_nvidia_no_driver_falls_to_default(self):
        # 节点未上报驱动 → 保守放行（不按 driver 过滤）；default 优先（driver 未知时
        # driver-constrained 条目不越过 default，避免误选旧驱动镜像）
        assert image_catalog.pick_image(engine="vllm", arch="nvidia") == "vllm/vllm-openai:v0.35.0"

    def test_sglang_picks_by_driver(self):
        assert (
            image_catalog.pick_image(
                engine="sglang", arch="nvidia", gpu_model="NVIDIA A100-80G", driver_version="595.84"
            )
            == "lmsysorg/sglang:v1.0.0"
        )
        assert (
            image_catalog.pick_image(
                engine="sglang", arch="nvidia", gpu_model="NVIDIA A100-80G", driver_version="575.51"
            )
            == "lmsysorg/sglang:v0.5.19-cu129"
        )
        assert (
            image_catalog.pick_image(engine="sglang", arch="nvidia", driver_version="565.77")
            == "lmsysorg/sglang:v0.4.10-cu126"
        )
        assert (
            image_catalog.pick_image(engine="sglang", arch="nvidia", driver_version="535.29")
            == "lmsysorg/sglang:v0.4.6.post1-cu121"
        )
        # cu118 线原生地板 520（470 实测 CUDA init 失败）
        assert (
            image_catalog.pick_image(engine="sglang", arch="nvidia", driver_version="520.61")
            == "lmsysorg/sglang:v0.4.2-cu118"
        )
        assert image_catalog.pick_image(engine="sglang", arch="nvidia", driver_version="470.256.02") is None

    def test_sglang_turing_pins_04x(self):
        """SGLang 0.5.x 在 sm75(Turing) 崩（sgl_kernel cutlass DSL 无 sm_75，595.84 实测起服务即崩）；
        Turing 卡命中具体 gpu_model 条目回落 0.4.10-cu126，非 Turing 卡不受影响。"""
        assert (
            image_catalog.pick_image(
                engine="sglang", arch="nvidia", driver_version="595.84", gpu_model="NVIDIA GeForce RTX 2080 Ti"
            )
            == "lmsysorg/sglang:v0.4.10-cu126"
        )
        assert (
            image_catalog.pick_image(
                engine="sglang", arch="nvidia", driver_version="575.51", gpu_model="NVIDIA GeForce RTX 2080 Ti"
            )
            == "lmsysorg/sglang:v0.4.10-cu126"
        )
        assert (
            image_catalog.pick_image(
                engine="sglang", arch="nvidia", driver_version="595.84", gpu_model="NVIDIA A100-80G"
            )
            == "lmsysorg/sglang:v1.0.0"
        )

    def test_llamacpp_copper_ladder(self):
        assert (
            image_catalog.pick_image(engine="llamacpp", arch="nvidia", driver_version="575.64")
            == "ghcr.io/ggml-org/llama.cpp:server-cuda"
        )
        assert (
            image_catalog.pick_image(engine="llamacpp", arch="nvidia", driver_version="579.99")
            == "ghcr.io/ggml-org/llama.cpp:server-cuda"
        )
        assert (
            image_catalog.pick_image(engine="llamacpp", arch="nvidia", driver_version="580.00")
            == "ghcr.io/ggml-org/llama.cpp:server-cuda13"
        )
        assert (
            image_catalog.pick_image(engine="llamacpp", arch="nvidia", driver_version="595.84")
            == "ghcr.io/ggml-org/llama.cpp:server-cuda13"
        )
        assert image_catalog.pick_image(engine="llamacpp", arch="nvidia", driver_version="569.99") is None

    def test_cann_by_soc_model(self):
        # 310P 只保留 0.30.0：0.23/0.26/0.27 的 310P 镜像内置空 triton 目录，导入即崩
        assert (
            image_catalog.pick_image(engine="vllm", arch="cann", gpu_model="310P3", driver_version="25.2.3")
            == "quay.io/ascend/vllm-ascend:v0.30.0-310p-openeuler"
        )
        assert image_catalog.pick_image(
            engine="vllm", arch="cann", gpu_model="Ascend 910B", driver_version="24.1.0"
        ).endswith("v0.23.0rc1")
        assert image_catalog.pick_image(
            engine="vllm", arch="cann", gpu_model="Atlas A3 910C", driver_version="24.1.0"
        ).endswith("-a3")
        assert image_catalog.pick_image(
            engine="vllm", arch="cann", gpu_model="Atlas A5 950DT", driver_version="26.0.0"
        ).endswith("-950dt")

    @pytest.mark.parametrize(
        ("version", "release"),
        [
            ("0.26.0", "0.26.0rc2"),
            ("0.27.1", "0.27.1rc1"),
            ("0.30.0", "0.30.0"),
            ("0.32.0", "0.32.0rc1"),
            ("0.34.0", "0.34.0rc1"),
            ("0.35.0", "0.35.0rc1"),
        ],
    )
    @pytest.mark.parametrize(
        ("model", "driver", "suffix"),
        [
            ("Ascend 910B", "25.5.5", ""),
            ("Ascend910_9362", "25.5.5", "-a3"),
            ("Ascend910_9391", "25.5.5", "-a3"),
            ("Atlas A5 950DT", "26.0", "-a5"),
        ],
    )
    def test_vllm_ascend_variants(self, version, release, model, driver, suffix):
        filters = dict(engine="vllm", arch="cann", gpu_model=model, driver_version=driver, engine_version=version)
        entries = resolve_images(**filters)
        expected = f"quay.io/ascend/vllm-ascend:v{release}{suffix}-openeuler"
        assert [entry.image for entry in entries] == [expected]
        assert list_entries(**filters) == entries
        assert "--enforce-eager" not in entries[0].params.get("args", [])

    def test_vllm_ascend_driver_and_soc_boundaries(self):
        hw = dict(engine="vllm", arch="cann", gpu_model="Ascend910_9362")
        assert image_catalog.pick_image(**hw, driver_version="25.5.5").endswith(":v0.30.0-a3-openeuler")
        assert image_catalog.pick_image(**hw, driver_version="25.5.4").endswith(":v0.23.0rc1-a3")
        assert not resolve_images(**hw, driver_version="25.5.4", engine_version="0.30.0")
        for model in ("310P3", "300I"):
            entries = resolve_images(engine="vllm", arch="cann", gpu_model=model, driver_version="25.5.5")
            assert [entry.id for entry in entries] == ["vllm-ascend-310p-0300"]
            assert "--enforce-eager" in entries[0].params["args"]

    def test_specificity_gpu_specific_ranks_higher(self):
        # cann 910b/910c gpu_model 具体；default 910b 排在前面
        items = resolve_images(engine="vllm", arch="cann", gpu_model="Ascend 910B")
        assert items[0].id == "vllm-ascend-910b"

    def test_engine_version_filter(self):
        # 0.23.0 has official CUDA 13.0 and CUDA 12.9 variants; the nonexistent cu121 tag stays removed.
        # With no driver, the new CUDA 12.9 variant is withheld until its floor can be checked.
        items = resolve_images(engine="vllm", arch="nvidia", engine_version="0.23.0")
        assert {e.id for e in items} == {"vllm-nvidia-default"}
        # 0.27.1 双通道：cu130（≥580）+ cu129（≥575 兜底）
        items = resolve_images(engine="vllm", arch="nvidia", engine_version="0.27.1")
        assert {e.id for e in items} == {"vllm-0271-nvidia-cu130", "vllm-nvidia-cu129"}

    def test_added_vllm_versions_use_official_exact_tags(self):
        expected = {
            "0.9.1": "vllm/vllm-openai:v0.9.1",
            "0.9.2": "vllm/vllm-openai:v0.9.2",
            "0.10.0": "vllm/vllm-openai:v0.10.0",
            "0.10.1": "vllm/vllm-openai:v0.10.1",
            "0.10.1.1": "vllm/vllm-openai:v0.10.1.1",
            "0.10.2": "vllm/vllm-openai:v0.10.2",
            "0.11.0": "vllm/vllm-openai:v0.11.0",
            "0.11.1": "vllm/vllm-openai:v0.11.1",
            "0.11.2": "vllm/vllm-openai:v0.11.2",
            "0.12.0": "vllm/vllm-openai:v0.12.0",
            "0.13.0": "vllm/vllm-openai:v0.13.0",
            "0.14.0": "vllm/vllm-openai:v0.14.0-cu130",
            "0.14.1": "vllm/vllm-openai:v0.14.1-cu130",
            "0.15.0": "vllm/vllm-openai:v0.15.0-cu130",
            "0.15.1": "vllm/vllm-openai:v0.15.1-cu130",
            "0.16.0": "vllm/vllm-openai:v0.16.0-cu130",
            "0.17.0": "vllm/vllm-openai:v0.17.0-cu130",
            "0.17.1": "vllm/vllm-openai:v0.17.1-cu130",
            "0.18.0": "vllm/vllm-openai:v0.18.0-cu130",
            "0.18.1": "vllm/vllm-openai:v0.18.1-cu130",
            "0.19.0": "vllm/vllm-openai:v0.19.0-cu130",
            "0.19.1": "vllm/vllm-openai:v0.19.1-cu130",
            "0.20.0": "vllm/vllm-openai:v0.20.0",
            "0.20.1": "vllm/vllm-openai:v0.20.1",
            "0.20.2": "vllm/vllm-openai:v0.20.2",
            "0.21.0": "vllm/vllm-openai:v0.21.0",
            "0.22.0": "vllm/vllm-openai:v0.22.0",
            "0.22.1": "vllm/vllm-openai:v0.22.1",
            "0.24.0": "vllm/vllm-openai:v0.24.0",
            "0.25.0": "vllm/vllm-openai:v0.25.0",
            "0.25.1": "vllm/vllm-openai:v0.25.1",
            "0.26.0": "vllm/vllm-openai:v0.26.0",
            "0.27.0": "vllm/vllm-openai:v0.27.0",
            "0.28.0": "vllm/vllm-openai:v0.28.0",
            "0.29.0": "vllm/vllm-openai:v0.29.0",
            "0.30.0": "vllm/vllm-openai:v0.30.0",
            "0.32.0": "vllm/vllm-openai:v0.32.0",
            "0.34.0": "vllm/vllm-openai:v0.34.0",
            "0.35.0": "vllm/vllm-openai:v0.35.0",
        }
        for version, image in expected.items():
            assert (
                image_catalog.pick_image(engine="vllm", arch="nvidia", driver_version="595.84", engine_version=version)
                == image
            )
        assert image_catalog.pick_image(engine="vllm", arch="nvidia", engine_version="0.10.2") is None
        assert (
            image_catalog.pick_image(engine="vllm", arch="nvidia", driver_version="520.61.05", engine_version="0.6.6")
            is None
        )
        assert (
            image_catalog.pick_image(engine="vllm", arch="nvidia", driver_version="535.288.01", engine_version="0.6.6")
            == "vllm/vllm-openai:v0.6.6"
        )
        assert (
            image_catalog.pick_image(engine="vllm", arch="nvidia", driver_version="595.84", engine_version="0.6.6")
            == "vllm/vllm-openai:v0.6.6"
        )
        assert (
            image_catalog.pick_image(engine="vllm", arch="nvidia", driver_version="570.211", engine_version="0.10.2")
            == "vllm/vllm-openai:v0.10.2"
        )
        assert (
            image_catalog.pick_image(engine="vllm", arch="nvidia", driver_version="575.64", engine_version="0.13.0")
            == "vllm/vllm-openai:v0.13.0"
        )

        # Releases with two CUDA lanes choose CUDA 12.9 below the native CUDA 13 floor.
        for version in (
            "0.14.0",
            "0.15.0",
            "0.17.0",
            "0.18.0",
            "0.19.0",
            "0.20.0",
            "0.20.1",
            "0.22.0",
            "0.25.0",
            "0.27.0",
            "0.32.0",
        ):
            expected_cu129 = f"vllm/vllm-openai:v{version}"
            if version in ("0.20.0", "0.20.1", "0.22.0", "0.25.0", "0.27.0", "0.32.0"):
                expected_cu129 += "-cu129"
            assert (
                image_catalog.pick_image(engine="vllm", arch="nvidia", driver_version="575.64", engine_version=version)
                == expected_cu129
            )
        assert (
            image_catalog.pick_image(engine="vllm", arch="nvidia", driver_version="569.99", engine_version="0.9.2")
            is None
        )
        assert (
            image_catalog.pick_image(engine="vllm", arch="nvidia", driver_version="574.99", engine_version="0.11.1")
            is None
        )

        # New image versions have an explicit API vocabulary, so the adapter won't assume latest flags.
        for version in ("0.9.1", "0.9.2", "0.10.0", "0.10.1", "0.10.1.1"):
            vocab = image_catalog.engine_vocab("vllm", version)
            assert vocab is not None and vocab.pooling_flags == "task" and vocab.multinode is False
        vocab = image_catalog.engine_vocab("vllm", "0.11.1")
        assert vocab is not None and vocab.pooling_flags == "runner_convert" and vocab.multinode is False
        vocab = image_catalog.engine_vocab("vllm", "0.6.6")
        assert vocab is not None
        assert vocab.pooling_flags == "task" and vocab.multinode is False
        assert vocab.tool_parsers == ["hermes"] and vocab.reasoning_parsers == []
        for version in (
            "0.14.0",
            "0.15.0",
            "0.17.0",
            "0.18.0",
            "0.19.0",
            "0.20.0",
            "0.20.1",
            "0.22.0",
            "0.25.0",
            "0.27.0",
            "0.32.0",
            "0.34.0",
            "0.35.0",
        ):
            vocab = image_catalog.engine_vocab("vllm", version)
            assert vocab is not None and vocab.pooling_flags == "runner_convert" and vocab.multinode is True

    def test_vllm_0340_single_cuda_build_with_compat_gates(self):
        """vLLM 0.34.0 上游只发 CUDA 13.0 构建（Docker Hub 无 cu129 变体）：驱动 ≥580 原生
        可用，575-579 没有镜像；R535/R570 数据中心卡走官方兼容开关（同一镜像），GeForce 不适用。"""
        assert (
            image_catalog.pick_image(engine="vllm", arch="nvidia", driver_version="595.84", engine_version="0.34.0")
            == "vllm/vllm-openai:v0.34.0"
        )
        assert (
            image_catalog.pick_image(engine="vllm", arch="nvidia", driver_version="575.64", engine_version="0.34.0")
            is None
        )
        for driver in ("535.288.01", "570.211.01"):
            entry = image_catalog.pick_entry(
                engine="vllm",
                arch="nvidia",
                gpu_model="NVIDIA A100-SXM4-80GB",
                driver_version=driver,
                engine_version="0.34.0",
            )
            assert entry is not None and entry.image == "vllm/vllm-openai:v0.34.0"
            assert entry.params["env"]["VLLM_ENABLE_CUDA_COMPATIBILITY"] == "1"
            assert entry.gpu_model_required and entry.driver_required
        assert (
            image_catalog.pick_image(
                engine="vllm",
                arch="nvidia",
                gpu_model="NVIDIA GeForce RTX 2080 Ti",
                driver_version="535.288.01",
                engine_version="0.34.0",
            )
            is None
        )

    def test_vllm_0340_registers_engram_parsers(self):
        """0.34.0 是 --engram-config disk_offload 可用的最低版本；平台会注入的解析器名
        （hermes 兜底、Qwen3/Qwen4Exp 的 qwen3_coder + qwen3）按该版源码核实都在。"""
        vocab = image_catalog.engine_vocab("vllm", "0.34.0")
        assert vocab is not None
        assert {"hermes", "qwen3_coder"} <= set(vocab.tool_parsers)
        assert "qwen3" in vocab.reasoning_parsers

    def test_vllm_cuda129_forward_compat_expands_supported_driver_branches(self):
        versions = (
            "0.17.0",
            "0.17.1",
            "0.18.0",
            "0.18.1",
            "0.19.0",
            "0.19.1",
            "0.20.0",
            "0.20.1",
            "0.20.2",
            "0.21.0",
            "0.22.0",
            "0.22.1",
            "0.23.0",
            "0.24.0",
            "0.25.0",
            "0.25.1",
            "0.26.0",
            "0.27.0",
            "0.27.1",
            "0.28.0",
            "0.29.0",
            "0.30.0",
            "0.32.0",
        )
        for version in versions:
            image = f"vllm/vllm-openai:v{version}"
            if tuple(int(part) for part in version.split(".")) >= (0, 20, 0):
                image += "-cu129"
            for driver in ("535.288.01", "570.211.01"):
                entries = image_catalog.resolve_images(
                    engine="vllm",
                    arch="nvidia",
                    gpu_model="NVIDIA A100-SXM4-80GB",
                    driver_version=driver,
                    engine_version=version,
                )
                compat = [e for e in entries if e.params.get("env", {}).get("VLLM_ENABLE_CUDA_COMPATIBILITY") == "1"]
                assert any(e.image == image for e in compat), (version, driver, [e.image for e in compat])
                assert all(e.gpu_model_required and e.driver_required for e in compat)
            assert (
                image_catalog.pick_image(
                    engine="vllm",
                    arch="nvidia",
                    gpu_model="NVIDIA GeForce RTX 2080 Ti",
                    driver_version="535.288.01",
                    engine_version=version,
                )
                is None
            )
        assert (
            image_catalog.pick_image(engine="vllm", arch="nvidia", driver_version="535.288.01", engine_version="0.20.0")
            is None
        )

    def test_added_vllm_cuda13_versions_use_official_compatibility_gates(self):
        for version in ("0.17.0", "0.18.0", "0.19.0", "0.20.0", "0.20.1"):
            tag = f"vllm/vllm-openai:v{version}"
            if version not in ("0.20.0", "0.20.1"):
                tag += "-cu130"
            for driver in ("535.288.01", "570.211.01"):
                entry = image_catalog.pick_entry(
                    engine="vllm",
                    arch="nvidia",
                    gpu_model="NVIDIA A100-SXM4-80GB",
                    driver_version=driver,
                    engine_version=version,
                )
                assert entry is not None and entry.image == tag
                assert entry.params["env"]["VLLM_ENABLE_CUDA_COMPATIBILITY"] == "1"
                assert entry.gpu_model_required and entry.driver_required
            assert (
                image_catalog.pick_image(
                    engine="vllm",
                    arch="nvidia",
                    gpu_model="NVIDIA GeForce RTX 2080 Ti",
                    driver_version="535.288.01",
                    engine_version=version,
                )
                is None
            )

    def test_vllm_cuda_forward_compat_is_limited_to_known_datacenter_gpus(self):
        a100 = image_catalog.pick_entry(
            engine="vllm",
            arch="nvidia",
            gpu_model="NVIDIA A100-SXM4-80GB",
            driver_version="535.288.01",
            engine_version="0.17.1",
        )
        assert a100 is not None
        assert a100.image == "vllm/vllm-openai:v0.17.1-cu130"
        assert a100.params["env"]["VLLM_ENABLE_CUDA_COMPATIBILITY"] == "1"
        assert a100.gpu_model_required and a100.driver_required
        a2 = image_catalog.pick_entry(
            engine="vllm",
            arch="nvidia",
            gpu_model="NVIDIA A2",
            driver_version="535.288.01",
            engine_version="0.17.1",
        )
        assert a2 is not None and a2.image == "vllm/vllm-openai:v0.17.1-cu130"
        a16 = image_catalog.pick_entry(
            engine="vllm",
            arch="nvidia",
            gpu_model="NVIDIA A16",
            driver_version="570.211.01",
            engine_version="0.18.1",
        )
        assert a16 is not None and a16.image == "vllm/vllm-openai:v0.18.1-cu130"
        ax800 = image_catalog.pick_entry(
            engine="vllm",
            arch="nvidia",
            gpu_model="NVIDIA AX800",
            driver_version="535.288.01",
            engine_version="0.17.1",
        )
        assert ax800 is not None and ax800.image == "vllm/vllm-openai:v0.17.1-cu130"
        assert (
            image_catalog.pick_image(
                engine="vllm",
                arch="nvidia",
                gpu_model="NVIDIA A100-SXM4-80GB",
                driver_version="535.288.01",
            )
            == "vllm/vllm-openai:v0.27.1"
        )

        assert (
            image_catalog.pick_image(
                engine="vllm",
                arch="nvidia",
                gpu_model="NVIDIA GeForce RTX 2080 Ti",
                driver_version="535.288.01",
                engine_version="0.17.1",
            )
            is None
        )
        unknown_driver_entry = image_catalog.pick_entry(
            engine="vllm",
            arch="nvidia",
            gpu_model="NVIDIA A100-SXM4-80GB",
            engine_version="0.17.1",
        )
        # Unknown driver cannot pick either a native CUDA 13 or forward-compat image.
        assert unknown_driver_entry is None
        assert (
            image_catalog.pick_image(
                engine="vllm",
                arch="nvidia",
                gpu_model="NVIDIA B200",
                driver_version="535.288.01",
                engine_version="0.30.0",
            )
            is None
        )
        b200 = image_catalog.pick_entry(
            engine="vllm",
            arch="nvidia",
            gpu_model="NVIDIA B200",
            driver_version="570.211.01",
            engine_version="0.30.0",
        )
        assert b200 is not None and b200.params["env"]["VLLM_ENABLE_CUDA_COMPATIBILITY"] == "1"
        assert (
            image_catalog.pick_image(
                engine="vllm",
                arch="nvidia",
                gpu_model="NVIDIA GB300",
                driver_version="570.211.01",
                engine_version="0.30.0",
            )
            is None
        )
        assert all(
            not entry.gpu_model_required
            for entry in list_entries(engine="vllm", engine_version="0.17.1", driver_version="535.288.01")
        )

    def test_expanded_official_sglang_versions_and_vocab_gates(self):
        expected = {
            "0.5.5.post3": ("580.173", "lmsysorg/sglang:v0.5.5.post3"),
            "0.5.7": ("575.64", "lmsysorg/sglang:v0.5.7"),
            "0.5.8.post1": ("580.173", "lmsysorg/sglang:v0.5.8.post1-cu130"),
            "0.5.10": ("575.64", "lmsysorg/sglang:v0.5.10"),
            "0.5.11": ("580.173", "lmsysorg/sglang:v0.5.11"),
            "0.5.12.post1": ("580.173", "lmsysorg/sglang:v0.5.12.post1"),
            "0.5.13.post1": ("580.173", "lmsysorg/sglang:v0.5.13.post1"),
            "0.5.15.post1": ("580.173", "lmsysorg/sglang:v0.5.15.post1"),
            "0.5.16": ("580.173", "lmsysorg/sglang:v0.5.16"),
            "0.5.18": ("580.173", "lmsysorg/sglang:v0.5.18"),
            "0.5.19": ("580.173", "lmsysorg/sglang:v0.5.19"),
            "0.5.20": ("580.173", "lmsysorg/sglang:v0.5.20"),
            "0.5.21": ("580.173", "lmsysorg/sglang:v0.5.21"),
            "0.5.22": ("580.173", "lmsysorg/sglang:v0.5.22"),
            "0.5.23": ("580.173", "lmsysorg/sglang:v0.5.23"),
        }
        for version, (driver, image) in expected.items():
            assert (
                image_catalog.pick_image(
                    engine="sglang",
                    arch="nvidia",
                    gpu_model="NVIDIA A100-80G",
                    driver_version=driver,
                    engine_version=version,
                )
                == image
            )
        assert (
            image_catalog.pick_image(
                engine="sglang",
                arch="nvidia",
                gpu_model="NVIDIA A100-80G",
                driver_version="575.64",
                engine_version="0.5.12.post1",
            )
            == "lmsysorg/sglang:v0.5.12.post1-cu129"
        )
        assert image_catalog.engine_vocab("sglang", "0.5.11").parser_auto is False
        assert image_catalog.engine_vocab("sglang", "0.5.12").parser_auto is True
        assert (
            image_catalog.pick_image(
                engine="sglang",
                arch="nvidia",
                gpu_model="NVIDIA GeForce RTX 2080 Ti",
                driver_version="595.84",
                engine_version="0.5.20",
            )
            is None
        )

    def test_new_sglang_tags_match_cuda_channel_and_legacy_parser_vocab(self):
        expected = {
            "0.4.8": ("560.35", "lmsysorg/sglang:v0.4.8-cu126"),
            "0.4.9.post6": ("560.35", "lmsysorg/sglang:v0.4.9.post6-cu126"),
            "0.4.10.post2": ("560.35", "lmsysorg/sglang:v0.4.10.post2-cu126"),
            "0.5.1.post3": ("560.35", "lmsysorg/sglang:v0.5.1.post3-cu126"),
            "0.5.2": ("575.64", "lmsysorg/sglang:v0.5.2"),
            "0.5.3": ("575.64", "lmsysorg/sglang:v0.5.3-cu129"),
            "0.5.3.post3": ("575.64", "lmsysorg/sglang:v0.5.3.post3"),
            "0.5.4": ("575.64", "lmsysorg/sglang:v0.5.4"),
            "0.5.4.post3": ("575.64", "lmsysorg/sglang:v0.5.4.post3"),
            "0.5.10.post1": ("580.173", "lmsysorg/sglang:v0.5.10.post1-cu130"),
        }
        for version, (driver, image) in expected.items():
            assert (
                image_catalog.pick_image(
                    engine="sglang",
                    arch="nvidia",
                    gpu_model="NVIDIA A100-80G",
                    driver_version=driver,
                    engine_version=version,
                )
                == image
            )
            vocab = image_catalog.engine_vocab("sglang", version)
            assert vocab is not None and vocab.parser_auto is False

    def test_sglang_05_requires_known_supported_gpu_and_driver(self):
        for model in (
            "NVIDIA Tesla V100-SXM2-32GB",
            "NVIDIA Tesla P100-PCIE-16GB",
            "NVIDIA Tesla T4",
            "NVIDIA GeForce GTX 1080 Ti",
        ):
            assert (
                image_catalog.pick_image(
                    engine="sglang",
                    arch="nvidia",
                    gpu_model=model,
                    driver_version="595.84",
                    engine_version="0.5.20",
                )
                is None
            )

        assert (
            image_catalog.pick_image(engine="sglang", arch="nvidia", driver_version="595.84", engine_version="0.5.20")
            is None
        )
        assert (
            image_catalog.pick_image(
                engine="sglang", arch="nvidia", gpu_model="NVIDIA A100-80G", engine_version="0.5.20"
            )
            is None
        )

        # Matching legacy GPU names is case-insensitive; Ampere remains eligible.
        assert (
            image_catalog.pick_image(
                engine="sglang",
                arch="nvidia",
                gpu_model="nvidia tesla v100-sxm2-32gb",
                driver_version="595.84",
                engine_version="0.5.20",
            )
            is None
        )
        assert (
            image_catalog.pick_image(
                engine="sglang",
                arch="nvidia",
                gpu_model="NVIDIA A100-80G",
                driver_version="595.84",
                engine_version="0.5.20",
            )
            == "lmsysorg/sglang:v0.5.20"
        )

    def test_llamacpp_version_is_exact_and_never_falls_back_to_family_tag(self):
        assert (
            image_catalog.pick_image(engine="llamacpp", arch="nvidia", driver_version="595.84", engine_version="b10975")
            == "ghcr.io/ggml-org/llama.cpp:server-cuda13-b10975"
        )
        assert (
            image_catalog.pick_image(engine="llamacpp", arch="nvidia", driver_version="595.84", engine_version="b10991")
            == "ghcr.io/ggml-org/llama.cpp:server-cuda13-b10991"
        )
        assert (
            image_catalog.pick_image(engine="llamacpp", arch="nvidia", driver_version="595.84", engine_version="b11243")
            == "ghcr.io/ggml-org/llama.cpp:server-cuda13-b11243"
        )
        assert (
            image_catalog.pick_image(engine="llamacpp", arch="nvidia", driver_version="580.00", engine_version="b11243")
            == "ghcr.io/ggml-org/llama.cpp:server-cuda13-b11243"
        )
        assert (
            image_catalog.pick_image(engine="llamacpp", arch="nvidia", driver_version="575.64", engine_version="b10975")
            == "ghcr.io/ggml-org/llama.cpp:server-cuda12-b10975"
        )
        assert (
            image_catalog.pick_image(engine="llamacpp", arch="nvidia", driver_version="575.64", engine_version="b10991")
            == "ghcr.io/ggml-org/llama.cpp:server-cuda12-b10991"
        )
        assert (
            image_catalog.pick_image(engine="llamacpp", arch="nvidia", driver_version="575.64", engine_version="b11243")
            == "ghcr.io/ggml-org/llama.cpp:server-cuda12-b11243"
        )
        assert image_catalog.pick_image(engine="llamacpp", arch="nvidia", engine_version="b11243") is None
        assert (
            image_catalog.pick_image(engine="llamacpp", arch="nvidia", driver_version="595.84", engine_version="b00000")
            is None
        )

    def test_added_sglang_versions_and_turing_exclusion(self):
        assert (
            image_catalog.pick_image(
                engine="sglang",
                arch="nvidia",
                gpu_model="NVIDIA A100-80G",
                driver_version="595.84",
                engine_version="0.5.9",
            )
            == "lmsysorg/sglang:v0.5.9-cu130"
        )
        assert (
            image_catalog.pick_image(
                engine="sglang",
                arch="nvidia",
                gpu_model="NVIDIA A100-80G",
                driver_version="595.84",
                engine_version="0.5.14",
            )
            == "lmsysorg/sglang:v0.5.14-cu129"
        )
        assert (
            image_catalog.pick_image(
                engine="sglang",
                arch="nvidia",
                gpu_model="NVIDIA GeForce RTX 2080 Ti",
                driver_version="595.84",
                engine_version="0.5.14",
            )
            is None
        )

        # 未显式选 0.5.x 时 Turing 仍应回落到已实测的 0.4.10。
        assert (
            image_catalog.pick_image(
                engine="sglang",
                arch="nvidia",
                gpu_model="NVIDIA GeForce RTX 2080 Ti",
                driver_version="595.84",
            )
            == "lmsysorg/sglang:v0.4.10-cu126"
        )
        assert (
            image_catalog.pick_image(
                engine="sglang",
                arch="nvidia",
                gpu_model="NVIDIA T4",
                driver_version="595.84",
            )
            == "lmsysorg/sglang:v0.4.10-cu126"
        )

    def test_sglang_0300_uses_official_tested_image_and_legacy_vocab(self):
        assert (
            image_catalog.pick_image(
                engine="sglang",
                arch="nvidia",
                driver_version="595.84",
                engine_version="0.3.0",
            )
            == "lmsysorg/sglang:v0.3.0-cu118"
        )
        assert (
            image_catalog.pick_image(
                engine="sglang",
                arch="nvidia",
                driver_version="520.61",
                engine_version="0.3.0",
            )
            is None
        )
        vocab = image_catalog.engine_vocab("sglang", "0.3.0")
        assert vocab is not None
        assert not vocab.parser_auto and not vocab.metrics_flag
        assert not vocab.pp and not vocab.multinode

    def test_unknown_engine_returns_empty(self):
        assert image_catalog.pick_image(engine="tensorrt", arch="nvidia") is None

    def test_list_by_engine_version(self):
        items = list_entries(engine="vllm", engine_version="0.23.0")
        assert {e.id for e in items} == {
            "vllm-nvidia-default",
            "vllm-ascend-910b",
            "vllm-ascend-910c",
            "vllm-ascend-950dt",
        }

    def test_list_entries_versions_newest_first(self):
        """镜像版本下拉按返回顺序渲染——同组内版本必须从新到旧，无版本条目排在组尾。"""
        items = list_entries(engine="vllm", arch="nvidia")
        versions = [e.engine_version for e in items if e.engine_version]
        assert versions == sorted(versions, key=image_catalog.version_key, reverse=True)
        unversioned_at = next((i for i, e in enumerate(items) if not e.engine_version), len(items))
        assert all(e.engine_version for e in items[:unversioned_at])


class TestMergeStartArgs:
    def test_image_floor_system_override_user_override(self):
        # image: --dtype half ; system: --port 8000 --model /m ; user: --dtype float16 --trust-remote-code
        out = merge_start_args(
            ["--dtype", "half"],
            ["--port", "8000", "--model", "/m"],
            ["--dtype", "float16", "--trust-remote-code"],
            protected={"--port", "--model"},
        )
        # system 必控保住；user 覆盖 --dtype；image 补的 trust-remote-code 也进
        assert out.index("--port") < out.index("--model")
        assert "float16" in out
        assert "--trust-remote-code" in out
        assert "half" not in out  # image 的 --dtype half 被 user 覆盖

    def test_protected_immune_to_user(self):
        # user 试图改 --port（protected）→ 系统值保留
        out = merge_start_args([], ["--port", "8000"], ["--port", "9000"], protected={"--port"})
        assert "9000" not in out
        assert "8000" in out

    def test_image_floor_only(self):
        # system 空，image 补 --dtype half
        out = merge_start_args(["--dtype", "half"], [], [], protected=set())
        assert out == ["--dtype", "half"]

    def test_override_replaces_value_in_place(self):
        """用户层同名 flag 整体替换且保持在首次出现的位置，新 flag 追加末尾。"""
        out = merge_start_args([], ["--x", "1", "--y", "2"], ["--x", "9"], protected=set())
        assert out == ["--x", "9", "--y", "2"]


class TestAssembleEnv:
    def test_three_layer_env(self):
        from llmpod.apps.manager.deployment.engine.vllm import VLLMAdapter
        from llmpod.apps.manager.deployment.schemas import InstanceSpec, Topology, EngineConfig

        entry = ImageEntry(
            id="t", engine="vllm", arch="nvidia", image="x", params={"env": {"HF_HUB_OFFLINE": "1", "IMG_ONLY": "1"}}
        )
        inst = InstanceSpec(instance_id="i", assigned_gpus=[0], model_path="/m", served_model_name="m", port=8000)
        env = VLLMAdapter().assemble_env(inst, Topology(tp=1), EngineConfig(), entry, {"env": {"USER_VAR": "u"}})
        assert env["HF_HUB_OFFLINE"] == "1"  # image floor
        assert env["IMG_ONLY"] == "1"  # image floor（未被 system 覆盖）
        assert "USER_VAR" in env and env["USER_VAR"] == "u"  # user 最高


class TestCategoryDimension:
    """同一 engine 下按模型类别解析不同镜像（如 vllm-omni 各版本 categories 白名单）。

    语义（见 image_catalog.resolve_images）：不传 model_type = 只命中通用条目（现状）；
    传了 model_type，则专属条目的 categories 必须含它，通用条目在该引擎对该类别有专属
    镜像时退出候选——图像专属镜像不满足（如驱动不符）即 miss，绝不回落 chat 镜像。
    """

    def _entries(self) -> list[ImageEntry]:
        # 用内存桩直接构造：不依赖真实 JSON，锁定过滤语义本身
        return [
            ImageEntry(id="chat", engine="eax", arch="nvidia", driver=">=580", image="chat-img"),
            ImageEntry(
                id="img",
                engine="eax",
                arch="nvidia",
                driver=">=580",
                engine_version="9.9",
                image="img-img",
                categories=["image"],
            ),
        ]

    def _resolve(self, entries, monkeypatch, **kw):
        monkeypatch.setattr(image_catalog, "_load", lambda: tuple(entries))
        return [e.id for e in image_catalog.resolve_images(engine="eax", arch="nvidia", **kw)]

    def test_no_model_type_hits_only_generic(self, monkeypatch):
        assert self._resolve(self._entries(), monkeypatch, driver_version="595.84") == ["chat"]

    def test_chat_category_hits_generic(self, monkeypatch):
        # chat 类别：eax 对它没有专属镜像 → 通用条目仍是候选
        assert self._resolve(self._entries(), monkeypatch, driver_version="595.84", model_type="llm") == ["chat"]

    def test_image_category_hits_specialized(self, monkeypatch):
        assert self._resolve(self._entries(), monkeypatch, driver_version="595.84", model_type="image") == ["img"]

    def test_image_miss_never_falls_back_to_chat(self, monkeypatch):
        # 图像专属镜像驱动不符（>=580 vs 550）：通用 chat 条目必须被排除 → 无命中
        assert self._resolve(self._entries(), monkeypatch, driver_version="550", model_type="image") == []

    def test_engine_without_specialized_serves_all_generic(self, monkeypatch):
        # 未注册引擎没有专属条目时保留通用镜像
        entries = [ImageEntry(id="only", engine="eax", arch="nvidia", engine_version="1", image="x")]
        assert self._resolve(entries, monkeypatch, model_type="image") == ["only"]


class TestEngineCategorySupport:
    @pytest.mark.parametrize(
        ("engine", "model_type"),
        [("vllm", "image"), ("vllm", "tts"), ("sglang", "tts"), ("mindie", "image"), ("mindie", "stt")],
    )
    def test_unsupported_category_excluded_everywhere(self, monkeypatch, engine, model_type):
        entries = (
            ImageEntry(id="generic", engine=engine, arch="nvidia", image="generic-img"),
            ImageEntry(id="stale", engine=engine, arch="nvidia", image="stale-img", categories=[model_type]),
        )
        monkeypatch.setattr(image_catalog, "_load", lambda: entries)
        query = dict(engine=engine, arch="nvidia", model_type=model_type)
        assert not list_entries(**query)
        assert not list_entries(model_type=model_type)
        assert not resolve_images(**query)
        assert "未找到" in image_catalog.explain_unresolved(**query)
        assert len(list_entries(engine=engine)) == 2

    def test_list_across_engines_respects_each_category_and_version(self, monkeypatch):
        entries = (
            ImageEntry(id="old", engine="sglang", arch="nvidia", image="old-img", engine_version="0.5.9"),
            ImageEntry(id="new", engine="sglang", arch="nvidia", image="new-img", engine_version="0.5.10"),
            ImageEntry(id="v", engine="vllm", arch="nvidia", image="v-img", engine_version="0.7.3"),
            ImageEntry(id="m", engine="mindie", arch="cann", image="m-img"),
        )
        monkeypatch.setattr(image_catalog, "_load", lambda: entries)
        assert {entry.id for entry in list_entries(model_type="stt")} == {"new", "v"}
        detail = image_catalog.explain_unresolved(engine="sglang", arch="nvidia", model_type="stt")
        assert "new-img" in detail and "old-img" not in detail


class TestCategoryEngineFloor:
    """通用条目按「类别最低引擎版本」过滤：专属条目不受约束（以 catalog 存在性为准）。

    语义：某类别存在专属镜像条目时看条目；无专属条目时通用条目按该引擎对该类别的最低
    版本过滤（如 vLLM 的 stt ≥0.7.3、SGLang 的 image ≥0.5.18 / stt ≥0.5.10）。版本未知
    或引擎未注册不过滤（缺数据不卡）。
    """

    def _resolve(self, entries, monkeypatch, **kw):
        monkeypatch.setattr(image_catalog, "_load", lambda: tuple(entries))
        return [e.id for e in image_catalog.resolve_images(engine="vllm", arch="nvidia", **kw)]

    def _entries(self) -> list[ImageEntry]:
        return [
            ImageEntry(id="old", engine="vllm", arch="nvidia", engine_version="0.6.6", image="old-img"),
            ImageEntry(id="new", engine="vllm", arch="nvidia", engine_version="0.7.3", image="new-img"),
        ]

    def test_generic_stt_below_floor_excluded(self, monkeypatch):
        assert self._resolve(self._entries(), monkeypatch, model_type="stt") == ["new"]

    def test_no_model_type_not_filtered(self, monkeypatch):
        # 不传类别：与旧行为逐字一致，不过滤
        assert self._resolve(self._entries(), monkeypatch) == ["old", "new"]

    def test_specialized_entry_not_bound_by_floor(self, monkeypatch):
        # 专属条目（categories 命中）即使版本低于通用下限也保留：以 catalog 为准
        entries = [
            ImageEntry(id="asr", engine="vllm", arch="nvidia", engine_version="0.6.6", image="i", categories=["stt"])
        ]
        assert self._resolve(entries, monkeypatch, model_type="stt") == ["asr"]

    def test_version_unknown_not_filtered(self, monkeypatch):
        # 版本未知的通用条目不过滤（缺数据不卡）
        entries = [ImageEntry(id="v", engine="vllm", arch="nvidia", image="v-img")]
        assert self._resolve(entries, monkeypatch, model_type="stt") == ["v"]

    def test_unregistered_engine_not_filtered(self, monkeypatch):
        # 引擎未注册（get_adapter 拒绝）时下限表为空，不过滤；用桩引擎名验证不抛
        entries = [ImageEntry(id="x", engine="eax", arch="nvidia", engine_version="0.1", image="x-img")]
        monkeypatch.setattr(image_catalog, "_load", lambda: tuple(entries))
        assert [e.id for e in image_catalog.resolve_images(engine="eax", arch="nvidia", model_type="stt")] == ["x"]


class TestRealCatalogCategoryResolution:
    """真实 catalog 的类别解析：TTS 必须落到 omni 镜像，而不是 chat 通用镜像。

    TTS 端点（/v1/audio/speech）只存在于 vLLM-Omni，通用 vllm-openai 镜像没有它。
    若 tts 解析出通用镜像，部署会带着 --omni 起一个没有 omni 的容器，必然启动失败。
    """

    def test_tts_resolves_to_omni_image(self):
        entry = image_catalog.pick_entry(
            engine="vllm-omni",
            arch="nvidia",
            gpu_model="NVIDIA H100-SXM-80GB",
            driver_version="595.84",
            engine_version="0.34.0",
            model_type="tts",
        )
        assert entry is not None
        assert entry.image == "vllm/vllm-omni:v0.34.0"

    def test_image_still_resolves_to_omni_image(self):
        entry = image_catalog.pick_entry(
            engine="vllm-omni",
            arch="nvidia",
            gpu_model="NVIDIA H100-SXM-80GB",
            driver_version="595.84",
            engine_version="0.34.0",
            model_type="image",
        )
        assert entry is not None and entry.image == "vllm/vllm-omni:v0.34.0"

    def test_previous_omni_versions_resolve(self):
        """catalog 收录的其它稳定 omni 构建（0.32.0/0.30.0/0.28.0/0.26.0）同样按类别解析到对应镜像。"""
        for version in ("0.32.0", "0.30.0", "0.28.0", "0.26.0"):
            for model_type in ("image", "tts"):
                entry = image_catalog.pick_entry(
                    engine="vllm-omni",
                    arch="nvidia",
                    gpu_model="NVIDIA H100-SXM-80GB",
                    driver_version="595.84",
                    engine_version=version,
                    model_type=model_type,
                )
                assert entry is not None and entry.image == f"vllm/vllm-omni:v{version}", (version, model_type)

    def test_omni_image_versions_listed_desc(self):
        """image 类别只列 omni 专属条目，版本按从新到旧排列（0.34.0 为首选）。"""
        versions = [
            e.engine_version
            for e in image_catalog.list_entries(
                engine="vllm-omni",
                arch="nvidia",
                gpu_model="NVIDIA H100-SXM-80GB",
                driver_version="595.84",
                model_type="image",
            )
        ]
        assert versions == ["0.34.0", "0.32.0", "0.30.0", "0.28.0", "0.26.0"]

    def test_vllm_stt_versions_respect_floor(self):
        """vLLM 语音识别走通用镜像，低于 0.7.3 的版本不再列出/解析。"""
        versions = [
            e.engine_version
            for e in image_catalog.list_entries(
                engine="vllm",
                arch="nvidia",
                gpu_model="NVIDIA H100-SXM-80GB",
                driver_version="595.84",
                model_type="stt",
            )
        ]
        assert "0.6.6" not in versions
        assert all(image_catalog.version_key(v) >= image_catalog.version_key("0.7.3") for v in versions if v)
        # 通用条目：<0.7.3 的解析被拒
        assert (
            image_catalog.pick_entry(
                engine="vllm", arch="nvidia", driver_version="550.16", engine_version="0.6.6", model_type="stt"
            )
            is None
        )

    def test_sglang_image_versions_respect_floor(self):
        """SGLang 文生图走通用镜像，低于 0.5.18 的版本不再列出/解析。"""
        versions = [
            e.engine_version
            for e in image_catalog.list_entries(
                engine="sglang",
                arch="nvidia",
                gpu_model="NVIDIA H100-SXM-80GB",
                driver_version="595.84",
                model_type="image",
            )
        ]
        assert versions
        assert all(image_catalog.version_key(v) >= image_catalog.version_key("0.5.18") for v in versions if v)

    def test_sglang_stt_uses_generic_entries(self):
        """SGLang 语音识别不再依赖专属条目：通用镜像从 0.5.10 起全档可选。

        删除 stt 专属条目后，低驱动（575）与高驱动（580）都能命中，且不再把 0.5.10~0.5.18
        等通用版本排除。
        """
        versions = {
            e.engine_version
            for e in image_catalog.list_entries(
                engine="sglang",
                arch="nvidia",
                gpu_model="NVIDIA H100-SXM-80GB",
                driver_version="595.84",
                model_type="stt",
            )
        }
        assert "0.5.10" in versions  # 通用条目承接（删专属条目之前会被排除）
        assert "0.5.19" in versions
        assert "0.5.23" in versions
        # 低驱动也能命中（不再只有 >=575,<580 那条专属条目）
        entry = image_catalog.pick_entry(
            engine="sglang", arch="nvidia", gpu_model="NVIDIA H100-SXM-80GB", driver_version="575.51", model_type="stt"
        )
        assert entry is not None and entry.categories is None and entry.engine_version == "0.5.19"

    def test_tts_never_falls_back_to_chat_image(self):
        """omni 专属镜像不满足驱动（<580）时，tts 必须 miss 而不是回落 chat 镜像。"""
        entry = image_catalog.pick_entry(
            engine="vllm-omni",
            arch="nvidia",
            gpu_model="NVIDIA H100-SXM-80GB",
            driver_version="550.54",
            engine_version="0.34.0",
            model_type="tts",
        )
        assert entry is None

    def test_sglang_stt_resolves_to_generic_entry_per_driver_lane(self):
        """STT 走通用镜像：≥580 落 cu130 线，575-579 落 cu129 线（不再有 stt 专属条目）。"""
        cases = {
            "595.84": "sglang-1000-nvidia-cu130",
            "580.173": "sglang-1000-nvidia-cu130",
            "579.90": "sglang-0519-nvidia-cu129",
            "575.51": "sglang-0519-nvidia-cu129",
        }
        for driver, entry_id in cases.items():
            entry = image_catalog.pick_entry(
                engine="sglang",
                arch="nvidia",
                gpu_model="NVIDIA H100-SXM-80GB",
                driver_version=driver,
                model_type="stt",
            )
            assert entry is not None and entry.id == entry_id, driver

    def test_sglang_stt_below_floor_misses(self):
        """语音识别自 0.5.10 起：低于下限的镜像不解析（驱动过老时无可用镜像）。"""
        entry = image_catalog.pick_entry(
            engine="sglang",
            arch="nvidia",
            gpu_model="NVIDIA H100-SXM-80GB",
            driver_version="550.54",
            model_type="stt",
        )
        assert entry is None


class TestExplainUnresolved:
    """resolve_image_ref 未命中时的人读诊断（inspect 降级提示用）。"""

    def test_ascend_distinguishes_missing_build_from_old_driver(self):
        query = dict(engine="vllm", arch="cann", engine_version="0.35.0")
        msg = image_catalog.explain_unresolved(**query, gpu_model="310P3", driver_version="25.5.5")
        assert "310P3" in msg and "0.30.0" in msg and "升级驱动" not in msg
        msg = image_catalog.explain_unresolved(**query, gpu_model="Ascend910_9362", driver_version="25.1")
        assert "0.35.0rc1-a3" in msg and ">=25.5.5" in msg and "25.1" in msg and "-a5" not in msg

    def test_states_target_driver_and_current(self):
        """驱动不满足 → 提示含真实镜像 + 目标驱动约束 + 当前驱动 + 行动建议。"""
        msg = image_catalog.explain_unresolved(
            engine="vllm",
            arch="nvidia",
            gpu_model="A100-80G",
            driver_version="550.54",
            engine_version="0.26.0",
        )
        assert "vllm/vllm-openai:v0.26.0-cu129" in msg  # 真实镜像摆出来
        assert ">=575" in msg  # 目标驱动版本
        assert "550.54" in msg  # 当前驱动
        assert "升级驱动" in msg or "换 image_tag" in msg

    def test_no_such_version(self):
        """版本不存在 → 明确说未找到该版本镜像。"""
        msg = image_catalog.explain_unresolved(
            engine="vllm",
            arch="nvidia",
            driver_version="550",
            engine_version="9.9.9",
        )
        assert "9.9.9" in msg and "未找到" in msg


class TestCatalogConsistency:
    """catalog 是运维可改的 JSON，写错架构会产出「选了必然被部署拒绝」的死条目。"""

    def test_entry_engine_and_arch_are_declared(self):
        """每条画像的引擎必须已注册，架构必须是该引擎 adapter 声明支持的。

        两个来源各说各话时的表现：条目在管理端镜像列表里正常展示，用户选了要到部署才被拒
        （曾经的 sglang+cann——镜像录了 910B/910C，而 SGLangAdapter 只声明 nvidia，
        build_device_config 对 cann 根本没实现）。
        """
        from llmpod.apps.manager.deployment.engine import get_adapter, registered_engines

        image_catalog.reload()
        known_engines = set(registered_engines())
        dead: list[str] = []
        for entry in list_entries():
            if entry.engine not in known_engines:
                dead.append(f"{entry.id}: 引擎 {entry.engine} 未注册")
            elif entry.arch not in get_adapter(entry.engine).supported_gpu_archs:
                dead.append(f"{entry.id}: {entry.engine}+{entry.arch} 未被该引擎声明支持")
        assert dead == [], f"镜像目录与引擎能力声明不一致：{dead}"


class TestRocmEntries:
    """AMD 条目的镜像引用必须是真实存在且与硬件匹配的。

    此前两条是占位值（Docker Hub 上不存在），任何用户选到都会在拉取阶段必然失败。
    """

    def test_vllm_rocm_defaults_to_latest_stable_with_fallback(self):
        """vLLM 的 AMD 默认条目取最新稳定版，旧版保留为回退（同一型号 glob）。"""
        default = image_catalog.pick_entry(engine="vllm", arch="rocm", gpu_model="AMD Radeon AI PRO R9700")
        assert default is not None
        assert default.image == "vllm/vllm-openai-rocm:v0.34.0"
        assert default.engine_version == "0.34.0"
        assert default.default is True

        pinned_older = image_catalog.pick_entry(
            engine="vllm", arch="rocm", gpu_model="AMD Radeon AI PRO R9700", engine_version="0.30.0"
        )
        assert pinned_older is not None
        assert pinned_older.image == "vllm/vllm-openai-rocm:v0.30.0"
        assert pinned_older.default is False

    def test_vllm_rocm_covers_any_amd_card(self):
        """AMD 条目按「全 AMD 兜底」匹配：采集器只给已知设备号人类可读型号名，
        其余卡上报为 ``AMD GPU 0x....``——不放开型号会在选卡阶段一律判无镜像。"""
        for model in ("AMD GPU 0x744c", "AMD Radeon AI PRO R9700", "AMD Instinct MI300X"):
            entry = image_catalog.pick_entry(engine="vllm", arch="rocm", gpu_model=model)
            assert entry is not None and entry.image == "vllm/vllm-openai-rocm:v0.34.0", model
        assert image_catalog.pick_entry(engine="vllm", arch="rocm", gpu_model=None) is not None

    def test_vllm_rocm_032_is_selectable_non_default(self):
        entry = image_catalog.pick_entry(
            engine="vllm", arch="rocm", gpu_model="AMD Radeon AI PRO R9700", engine_version="0.32.0"
        )
        assert entry is not None
        assert entry.image == "vllm/vllm-openai-rocm:v0.32.0"
        assert entry.default is False

    def test_vllm_rocm_025_plus_versions_all_selectable(self):
        """0.25 以上每个版本都有通用镜像条目（tag 均已核实存在于 Docker Hub），
        全部非 default（默认仍是 0.34.0）。"""
        for version in (
            "0.25.1",
            "0.26.0",
            "0.27.1",
            "0.28.0",
            "0.29.0",
            "0.30.0",
            "0.31.0",
            "0.32.0",
            "0.33.0",
            "0.34.0",
        ):
            entry = image_catalog.pick_entry(engine="vllm", arch="rocm", engine_version=version)
            assert entry is not None, version
            assert entry.image == f"vllm/vllm-openai-rocm:v{version}", version
            assert entry.default == (version == "0.34.0"), version
            assert entry.gpu_model == ["*"], version

    def test_sglang_rocm_has_no_entry(self):
        """SGLang 在 AMD 上暂无条目：官方 ROCm 镜像未经实测，先整体下架，
        待实测验证后再恢复（vLLM 仍是 AMD 上的可用引擎）。"""
        assert image_catalog.pick_entry(engine="sglang", arch="rocm", gpu_model="AMD Radeon AI PRO R9700") is None
        assert image_catalog.pick_entry(engine="sglang", arch="rocm", gpu_model="AMD Instinct MI300X") is None
        assert image_catalog.pick_entry(engine="sglang", arch="rocm", gpu_model=None) is None

    def test_rocm_entries_have_engine_vocab(self):
        """目录一致性：每个条目的引擎版本都要有参数词表（缺词表会在启动期才拒启）。"""
        missing = [
            f"{e.engine}:{e.engine_version}"
            for e in list_entries()
            if e.engine_version and image_catalog.engine_vocab(e.engine, e.engine_version) is None
        ]
        assert missing == []


class TestSglangLatestVersions:
    """SGLang 0.5.21～0.5.23 进入可选范围。

    上游自 0.5.20 起删除了整条 cu129 车道，这三个版本只有 cu130 构建
    （``vX-cu130`` 是 ``vX`` 的别名，同一镜像）。
    """

    def test_new_versions_are_selectable_by_version(self):
        """三条新版本各自能被精确选中。"""
        for version in ("0.5.21", "0.5.22", "0.5.23"):
            entry = image_catalog.pick_entry(
                engine="sglang",
                arch="nvidia",
                gpu_model="NVIDIA A100-80G",
                driver_version="580.173",
                engine_version=version,
            )
            assert entry is not None, version
            assert entry.image == f"lmsysorg/sglang:v{version}", version

    def test_new_versions_are_not_selectable_on_turing(self):
        """Turing（SM75）上 SGLang 0.5.x 起服务即崩，三条新版本必须被型号排除表挡住。"""
        for version in ("0.5.21", "0.5.22", "0.5.23"):
            entry = image_catalog.pick_entry(
                engine="sglang",
                arch="nvidia",
                gpu_model="NVIDIA GeForce RTX 2080 Ti",
                driver_version="580.173",
                engine_version=version,
            )
            assert entry is None, version

    def test_default_converges_to_latest_per_driver_lane(self):
        """默认条目按驱动带各一条：≥580 归 1.0.0，575-579 归 0.5.19-cu129。

        此前有 14 条条目都标着 default，排序打平后只有声明最前的 0.5.17 生效，
        其余全是死配置。这条用例锁住「每驱动带恰好一条默认」这件事。
        """

        def defaults_at(driver: str) -> list:
            return [
                e
                for e in list_entries(
                    engine="sglang", arch="nvidia", gpu_model="NVIDIA A100-80G", driver_version=driver
                )
                if e.default
            ]

        cu130 = defaults_at("580.173")
        assert [e.id for e in cu130] == ["sglang-1000-nvidia-cu130"]
        assert cu130[0].driver == ">=580"

        cu129 = defaults_at("575.51")
        assert [e.id for e in cu129] == ["sglang-0519-nvidia-cu129"]
        # cu129 条目必须带 <580 上界：否则 ≥575 在 595 驱动上同样放行，
        # 又因声明在前而抢走 1.0.0 的默认。
        assert cu129[0].driver == ">=575,<580"

    def test_default_lands_on_latest_lane_for_each_driver(self):
        """不手动选版本时的落点：≥580 拿最新 1.0.0，575-579 拿该线最高的 0.5.19。"""

        def pick(driver: str):
            return image_catalog.pick_entry(
                engine="sglang", arch="nvidia", gpu_model="NVIDIA A100-80G", driver_version=driver
            )

        assert pick("595.84").image == "lmsysorg/sglang:v1.0.0"
        assert pick("580.173").image == "lmsysorg/sglang:v1.0.0"
        # 上界下沿：579 与 575 都必须落在 cu129 线
        assert pick("579.90").image == "lmsysorg/sglang:v0.5.19-cu129"
        assert pick("575.51").image == "lmsysorg/sglang:v0.5.19-cu129"


class TestSglangListedVersions:
    """部署向导按引擎和模型类别查询，不指定卡型号或驱动。"""

    def test_lists_all_open_sglang_versions(self):
        """放开的版本：1.0.1、1.0.0、0.5.23、0.5.19；更早的 0.5.x 与 0.5.20～0.5.22 仍隐藏。"""
        from llmpod.apps.webserver.routes.admin.inference_image import list_inference_images

        payload = asyncio.run(
            list_inference_images(
                engine="sglang", arch=None, engine_version=None, gpu_model=None, driver_version=None, model_type="llm"
            )
        )
        visible = list(
            dict.fromkeys(e.engine_version for e in payload["data"] if e.engine_version and e.engine_version >= "0.5")
        )
        assert visible == ["1.0.1", "1.0.0", "0.5.23", "0.5.19"]
        # 0.5.10～0.5.22 中除 0.5.19 外仍保持隐藏。
        for hidden in (
            "0.5.10",
            "0.5.10.post1",
            "0.5.11",
            "0.5.12",
            "0.5.12.post1",
            "0.5.13",
            "0.5.13.post1",
            "0.5.14",
            "0.5.15",
            "0.5.15.post1",
            "0.5.16",
            "0.5.17",
            "0.5.18",
            "0.5.20",
            "0.5.21",
            "0.5.22",
        ):
            assert hidden not in visible

    def test_sglang_100_pinned_turing_excluded_and_default(self):
        """v1.0.0 可按版本精确选中、Turing 被排除，且 ≥580 默认落 1.0.0。"""
        entry = image_catalog.pick_entry(
            engine="sglang",
            arch="nvidia",
            gpu_model="NVIDIA A100-80G",
            driver_version="595.84",
            engine_version="1.0.0",
        )
        assert entry is not None and entry.image == "lmsysorg/sglang:v1.0.0"
        assert (
            image_catalog.pick_entry(
                engine="sglang",
                arch="nvidia",
                gpu_model="NVIDIA GeForce RTX 2080 Ti",
                driver_version="595.84",
                engine_version="1.0.0",
            )
            is None
        )
        assert (
            image_catalog.pick_image(
                engine="sglang", arch="nvidia", gpu_model="NVIDIA A100-80G", driver_version="595.84"
            )
            == "lmsysorg/sglang:v1.0.0"
        )

    def test_sglang_101_pinned_non_default(self):
        """v1.0.1 可按版本精确选中、Turing 被排除，默认仍为 1.0.0。"""
        entry = image_catalog.pick_entry(
            engine="sglang",
            arch="nvidia",
            gpu_model="NVIDIA A100-80G",
            driver_version="595.84",
            engine_version="1.0.1",
        )
        assert entry is not None and entry.image == "lmsysorg/sglang:v1.0.1"
        assert entry.default is False
        assert (
            image_catalog.pick_entry(
                engine="sglang",
                arch="nvidia",
                gpu_model="NVIDIA GeForce RTX 2080 Ti",
                driver_version="595.84",
                engine_version="1.0.1",
            )
            is None
        )

    def test_listed_default_matches_real_deployment(self):
        """前端预填用的无上下文解析结果，与带真实卡型号/驱动的解析结果是同一个版本。

        两者分叉时，管理员会看到「下拉显示一个、部署实际用另一个」，这正是本次要修的问题。
        """
        no_context = image_catalog.pick_image(engine="sglang", arch="nvidia")
        with_card = image_catalog.pick_image(
            engine="sglang", arch="nvidia", gpu_model="NVIDIA A100-80G", driver_version="580.173"
        )
        assert no_context == with_card == "lmsysorg/sglang:v1.0.0"

    def test_pinned_version_does_not_fall_back_when_driver_lacks_support(self):
        """手选 0.5.23 但驱动只有 575：精确匹配，无命中而不是悄悄换成 0.5.19。"""
        assert (
            image_catalog.pick_entry(
                engine="sglang",
                arch="nvidia",
                gpu_model="NVIDIA A100-80G",
                driver_version="575.51",
                engine_version="0.5.23",
            )
            is None
        )

    def test_listed_versions_respect_turing_exclusion_on_both_lanes(self):
        """放开列举不绕过型号排除表：Turing 卡在两条驱动带上都拿不到 0.5.x。

        列举只看引擎名，但部署按真实卡型号解析——这两条必须同时成立，
        否则「下拉能选」会变成「选了必然跑不起来」。
        """
        for model in ("NVIDIA GeForce RTX 2080 Ti", "Tesla T4"):
            for driver in ("580.173", "575.51"):
                entry = image_catalog.pick_entry(engine="sglang", arch="nvidia", gpu_model=model, driver_version=driver)
                assert entry is not None and entry.engine_version.startswith("0.4"), (model, driver)


def test_sglang_pinned_0517_preserves_driver_variant():
    for driver, suffix in [("575.65", "-cu129"), ("580.20", ""), ("595.84", "")]:
        image = image_catalog.pick_image(
            engine="sglang", arch="nvidia", engine_version="0.5.17", gpu_model="NVIDIA A100", driver_version=driver
        )
        assert image == "lmsysorg/sglang:v0.5.17" + suffix


def test_custom_mirror_keeps_declared_version_without_matching_hardware():
    ref, entry = image_catalog.resolve_image_ref(
        engine="mindie",
        arch="cann",
        gpu_model="Ascend 910",
        engine_version="2.3.1",
        explicit_image="private.registry/mindie:custom",
    )
    assert ref == "private.registry/mindie:custom"
    assert entry.engine_version == "2.3.1"
    assert entry.params == {}


def test_ascend_variant_required():
    for engine in ("mindie", "vllm"):
        hw = dict(engine=engine, arch="cann", gpu_model="Ascend910", driver_version="25.5.5")
        assert not resolve_images(**hw)
        msg = image_catalog.explain_unresolved(**hw)
        assert "NPU Name" in msg and "升级驱动" not in msg
    assert not resolve_images(engine="mindie", arch="cann", gpu_model="Ascend910_9362", driver_version="25.1")
    assert not resolve_images(engine="mindie", arch="cann", gpu_model="Ascend910_9362", engine_version="2.3.1")


def test_ascend_catalog_unknown_hardware_is_not_a_chip_choice():
    for engine in ("vllm", "mindie"):
        query = dict(engine=engine, arch="cann")
        assert image_catalog.list_entries(**query)
        assert not image_catalog.resolve_images(**query)
    query = dict(engine="vllm", arch="cann")
    assert not image_catalog.pick_image(**query, engine_version="0.35.0", driver_version="26.0")
    assert not image_catalog.pick_image(**query, engine_version="0.35.0", gpu_model="910C")
    assert image_catalog.pick_image(**query, gpu_model="910C").endswith("v0.23.0rc1-a3")
    assert "驱动" in image_catalog.explain_unresolved(
        **query, engine_version="0.35.0", gpu_model="910C", driver_version=None
    )
