"""Exercise the packaged udocker extractor even on CI volumes without FICLONE."""

import io
import os
from pathlib import Path
import subprocess
import tarfile
import tempfile
from unittest.mock import patch

from udocker import llmpod_cache as cache
from udocker.config import Config
from udocker.container.localrepo import LocalRepository
from udocker.container.structure import ContainerStructure


def layer(path, *names):
    with tarfile.open(path, "w") as archive:
        for name in names:
            member = tarfile.TarInfo(name)
            member.size = 1
            archive.addfile(member, io.BytesIO(b"x"))
    return str(path)


def main():
    with tempfile.TemporaryDirectory() as folder:
        repo = Path(folder)
        os.environ["UDOCKER_DIR"] = folder
        # Don't let an overly broad /tmp prefix mask whiteout failures in base/.
        Config.conf["tmpdir"] = str(repo / "tmp")
        (repo / "tmp").mkdir()
        extractor = ContainerStructure(LocalRepository(folder))._untar_layers
        layers = [
            layer(repo / "lower.tar", "etc/stale", "etc/keep", "opt/old"),
            layer(repo / "upper.tar", "etc/.wh.stale", "opt/.wh..wh..opq", "opt/new"),
        ]
        run = subprocess.run

        def copy(args, **kwargs):
            if args[0] == "cp":
                args = [arg for arg in args if arg != "--reflink=always"]
            return run(args, **kwargs)

        with patch.object(cache, "supported", return_value=True), patch.object(subprocess, "run", copy):
            for name in ("initial", "reuse"):
                root = repo / "containers" / name / "ROOT"
                root.mkdir(parents=True)
                assert cache.unpack(layers, root, extractor)
                assert (root.parent / ".llmpod-base").is_file()
                assert {p.name for p in (root / "etc").iterdir()} == {"keep"}
                assert {p.name for p in (root / "opt").iterdir()} == {"new"}
        print("udocker whiteouts on initial extraction and cache hit OK")


if __name__ == "__main__":
    main()
