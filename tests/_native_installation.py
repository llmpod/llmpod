"""安装程序测试共用的本地目录，只有升级切换用例需要初始化 SQLite。"""

from llmpod.apps.node.native_launcher import Installation

OLD = "26.9.30"
NEW = "26.10.1"


def make_installation(tmp_path):
    layout = Installation(tmp_path)
    layout.src.mkdir()
    (layout.src / "VERSION").write_text(OLD)
    (tmp_path / "runtime").mkdir()
    (tmp_path / "runtime/ID").write_text("base")
    layout.data.mkdir()
    layout.lock.touch()
    (layout.data / "node_id").write_text("node-1")
    return layout
