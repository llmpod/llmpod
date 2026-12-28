"""本地 udocker 测试镜像，无需连接仓库。"""

import hashlib
import json
import platform


def create_test_image(repo, tag: str, data: bytes):
    layers = repo / "layers"
    image = repo / "repos" / "test" / "service" / tag
    layers.mkdir(exist_ok=True)
    image.mkdir(parents=True)
    (image / "TAG").touch()
    (image / "v2").touch()

    def blob(content: bytes):
        digest = "sha256:" + hashlib.sha256(content).hexdigest()
        path = layers / digest
        path.write_bytes(content)
        (image / digest).symlink_to(path)
        return {"digest": digest, "size": len(content)}, path

    architecture = {"x86_64": "amd64", "aarch64": "arm64"}.get(platform.machine(), platform.machine())
    config, _ = blob(
        json.dumps(
            {
                "os": "linux",
                "architecture": architecture,
                "config": {"Entrypoint": ["fake-engine"]},
            }
        ).encode()
    )
    layer, path = blob(data)
    (image / "manifest").write_text(json.dumps({"config": config, "layers": [layer]}))
    return path
