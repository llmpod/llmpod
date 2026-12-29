"""只清理可核实的 udocker 工具、已释放的锁和空目录。"""

import fcntl
import hashlib
import io
import os
import tarfile

import pytest

from llmpod.apps.node.ops.udocker_cleanup import remove_installed_tools


@pytest.fixture
def repo(tmp_path):
    root = tmp_path / "udocker"
    for name in ("layers", "repos", "containers", ".llmpod/image-locks", ".llmpod/workloads", ".llmpod/tmp"):
        (root / name).mkdir(parents=True)
    package = tmp_path / "runtime/tools/udocker-englib-1.2.11.tar.gz"
    package.parent.mkdir(parents=True)
    with tarfile.open(package, "w:gz") as tar:
        for name in ("bin/proot-arm64-4_8_0", "lib/VERSION", "lib/libfakechroot.so", "doc/README.md"):
            path = root / name
            path.parent.mkdir(exist_ok=True)
            path.write_bytes(name.encode())
            tar.add(path, arcname=f"udocker_dir/{name}")
        (root / "bin/proot-arm64").symlink_to("proot-arm64-4_8_0")
        tar.add(root / "bin/proot-arm64", arcname="udocker_dir/bin/proot-arm64")
        extra = tarfile.TarInfo("setup.py")
        extra.size = 1
        tar.addfile(extra, io.BytesIO(b"1"))
    checksums = tmp_path / "runtime/NOTICES/SHA256SUMS"
    checksums.parent.mkdir()
    checksums.write_text(f"{hashlib.sha256(package.read_bytes()).hexdigest()}  {package.name}\n")
    return root


def test_new_node_removes_tools_and_empty_repository(repo):
    remove_installed_tools(repo.parent, repo)
    assert not repo.exists()
    remove_installed_tools(repo.parent, repo)


def test_repository_after_download_and_instance_removal(repo):
    (repo / "repos/test/reader").mkdir(parents=True)
    (repo / ".llmpod/pull.lock").touch()
    (repo / ".llmpod/image-locks" / ("a" * 32 + ".lock")).touch()
    (repo / "layers/.llmpod-download.lock").touch()
    (repo / "base").mkdir()
    (repo / "base" / ("." + "b" * 64 + ".lock")).touch()
    workload = repo / ".llmpod/workloads/llmpod-test"
    workload.mkdir()
    (workload / "lock").touch()
    remove_installed_tools(repo.parent, repo)
    assert not repo.exists()


def test_retained_images_and_user_files_survive(repo):
    layer = repo / "layers/sha256:layer"
    layer.write_bytes(b"shared")
    image = repo / "repos/test/tag"
    image.mkdir(parents=True)
    (image / layer.name).symlink_to(os.path.relpath(layer, image))
    (image / "manifest").write_text("untouched")
    (repo / "doc/notes").write_text("private")
    (repo / ".llmpod/image-locks/notes.lock").touch()
    remove_installed_tools(repo.parent, repo)
    assert not (repo / "lib").exists()
    assert not (repo / "bin").exists()
    assert (repo / "doc/notes").read_text() == "private"
    assert (repo / ".llmpod/image-locks/notes.lock").is_file()
    assert (image / layer.name).read_bytes() == b"shared"
    assert (image / "manifest").read_text() == "untouched"
    assert (repo / "containers").is_dir()


@pytest.mark.parametrize("changed", ["missing", "edited", "hardlink", "symlink", "dir", "archive", "busy", "creating"])
def test_unsafe_repository_preserves_complete_tools(repo, changed):
    doc = repo / "doc/README.md"
    if changed == "missing":
        doc.unlink()
    elif changed == "edited":
        doc.write_bytes(b"x" * doc.stat().st_size)
    elif changed == "hardlink":
        (repo / "duplicate").hardlink_to(doc)
    elif changed == "symlink":
        link = repo / "bin/proot-arm64"
        link.unlink()
        link.symlink_to(doc)
    elif changed == "dir":
        (repo / "doc").rename(repo.parent / "outside")
        (repo / "doc").symlink_to(repo.parent / "outside")
    elif changed == "archive":
        (repo.parent / "runtime/tools/udocker-englib-1.2.11.tar.gz").write_bytes(b"changed")
    elif changed == "busy":
        (repo / "containers/manual").mkdir()
    elif changed == "creating":
        (repo / ".llmpod/tmp/create-new").mkdir()
    with pytest.raises(ValueError):
        remove_installed_tools(repo.parent, repo)
    assert (repo / "lib/VERSION").is_file()
    assert (repo / "bin/proot-arm64-4_8_0").is_file()
    if changed != "missing":
        assert doc.exists()


def test_lock_in_use_blocks_all_cleanup(repo):
    lock = repo / ".llmpod/pull.lock"
    with lock.open("a") as stream:
        fcntl.flock(stream, fcntl.LOCK_EX)
        with pytest.raises(ValueError):
            remove_installed_tools(repo.parent, repo)
    assert lock.exists()
    assert (repo / "lib/VERSION").is_file()


@pytest.mark.parametrize("link", [False, True])
def test_external_repository_is_never_cleaned(repo, link):
    external = repo.rename(repo.parent / "other")
    if link:
        repo.symlink_to(external)
    with pytest.raises(ValueError):
        remove_installed_tools(repo.parent, repo if link else external)
    assert (external / "lib/VERSION").is_file()


def test_unknown_repository_directories_are_not_traversed(repo):
    notes = repo / "repos/.user-created"
    notes.mkdir()
    outside = repo.parent / "outside"
    (outside / "keep").mkdir(parents=True)
    (repo / "repos/linked").symlink_to(outside)
    remove_installed_tools(repo.parent, repo)
    assert (outside / "keep").is_dir()
    assert (repo / "repos/linked").is_symlink()
    assert notes.is_dir()


@pytest.mark.parametrize("reason", ["state", "symlink", "nonempty"])
def test_unconfirmed_workload_or_lock_prevents_removal(repo, reason):
    workload = repo / ".llmpod/workloads/llmpod-1"
    workload.mkdir()
    lock = workload / "lock"
    if reason == "state":
        lock.touch()
        (workload / "workload.json").write_text("{}")
    elif reason == "symlink":
        lock.symlink_to(repo / "lib/VERSION")
    else:
        lock.write_text("keep")
    with pytest.raises(ValueError):
        remove_installed_tools(repo.parent, repo)
    assert lock.exists()
    assert (repo / "lib/VERSION").is_file()
