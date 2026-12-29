"""节点部署、升级和清理共用的 Docker SDK 客户端。"""

import docker

_client: docker.DockerClient | None = None


def get_docker_client() -> docker.DockerClient:
    """首次使用时连接 Docker daemon，后续操作复用同一个客户端。"""
    global _client
    if _client is None:
        _client = docker.from_env()
    return _client
