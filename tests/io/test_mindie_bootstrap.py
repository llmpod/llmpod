"""实际执行昇腾推理镜像启动脚本中的配置准备步骤。"""

import json
import os
import subprocess

import pytest

from llmpod.apps.manager.deployment.engine import get_adapter
from llmpod.apps.manager.deployment.engine.mindie import _TOOLKIT_ENV
from llmpod.apps.manager.deployment.schemas import InstanceSpec, Topology


@pytest.mark.parametrize(("mode", "count"), [("P1", 1), ("P2", 1), ("", 8)])
def test_a3_bootstrap_keeps_model_config_and_limits_proot_tokenizers(tmp_path, mode, count):
    adapter = get_adapter("mindie")

    model = tmp_path / "model"
    model.mkdir()
    weights_config = model / "config.json"
    weights_config.write_text('{"torch_dtype": "bfloat16"}')
    inst = InstanceSpec(model_path=str(model), target_gpu_model="Ascend910_9362", gpu_arch="cann")
    script, _ = adapter.generate_start_args(inst, Topology(), {}, engine_version="3.1.0")
    prepare, separator, _ = script.partition(_TOOLKIT_ENV)
    assert separator
    work = tmp_path / "mindie"
    subprocess.run(
        ["bash", "-c", prepare.replace("/tmp/llmpod-mindie", str(work))],
        check=True,
        env={**os.environ, "container_execmode": mode},
    )
    config = json.loads((work / "config.json").read_text())
    assert config["BackendConfig"]["tokenizerProcessNumber"] == count
    assert config["ServerConfig"]["maxLinkNum"] == (32 if mode else 1000)
    assert weights_config.read_text() == '{"torch_dtype": "bfloat16"}'
