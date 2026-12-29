#!/bin/bash
# 本机构建源码包，按目标架构组装一个或两个 Linux 运行环境。
set -euo pipefail
# Keep glob order in build fingerprints independent of the caller's locale.
export LC_ALL=C
umask 022
host=$(dpkg --print-architecture)
target=$host
if [[ ${1:-} == --arch ]]; then
    target=${2:?缺少架构 amd64、arm64 或 all}
    shift 2
fi
case "$target" in
    amd64|arm64) targets=("$target") ;;
    all) targets=(amd64 arm64) ;;
    *) echo "不支持的架构 $target" >&2; exit 2 ;;
esac
[[ $# -ge 1 && $# -le 2 ]] || { echo "用法 $0 [--arch amd64|arm64|all] OUT [测试版本]" >&2; exit 2; }
src=$(cd -- "$(dirname -- "$0")" && pwd -P)
repo=$(cd -- "$src/../.." && pwd -P)
version=${2:-$(awk -F'"' '/^__version__ = /{print $2;exit}' "$repo/llmpod/__init__.py")}
[[ $version =~ ^[0-9]{1,4}(\.[0-9]{1,4}){2,3}(-(beta|test))?$ ]] || { echo "版本应为三段或四段数字，可带 -test 或 -beta 后缀" >&2; exit 2; }
if [[ $1 != --fingerprint ]]; then
    mkdir -p -- "$1"
    out=$(cd -- "$1" && pwd -P)
fi
work=$(mktemp -d)
trap 'rm -r -- "$work"' EXIT
cd "$repo"
# BEGIN RUNTIME
uv export --frozen --no-dev --extra node --no-emit-project -o "$work/node.txt" >/dev/null
runtime_fingerprint() {
    {
        printf 'linux/%s\n' "$1"
        grep -v '^#' "$work/node.txt"
        sed -n '/^# BEGIN RUNTIME$/,/^# END RUNTIME$/p' "$src/build.sh"
        cat scripts/udocker/{prepare-tools.sh,udocker,llmpod-node} llmpod/apps/node/native/{launcher,cli,state}.py
        sha256sum scripts/udocker/patches/*.{patch,py} /usr/share/ca-certificates/mozilla/*.crt
    } | sha256sum | cut -d' ' -f1
}
if [[ $1 == --fingerprint ]]; then
    for arch in "${targets[@]}"; do runtime_fingerprint "$arch"; done
    exit 0
fi

# 构建和复用运行包时都验证补丁行为。单独计算指纹不需要测试环境。
uv run --frozen --isolated python -m pytest -q tests/unit/test_udocker_patches.py

cpu_name() {
    case "$1" in
        amd64) echo x86_64 ;;
        arm64) echo aarch64 ;;
        *) echo "不支持的架构 $1" >&2; return 1 ;;
    esac
}
cache=${XDG_CACHE_HOME:-$HOME/.cache}/llmpod/python
python_dir() { echo "$cache/cpython-3.12.13-linux-$1-gnu"; }
host_cpu=$(cpu_name "$host")
uv python install --install-dir "$cache" --no-bin "cpython-3.12.13-linux-$host_cpu-gnu"
builder_python="$(python_dir "$host_cpu")/bin/python3"

build_runtime() {
    local arch=$1 cpu stage runtime site fingerprint archive diff
    cpu=$(cpu_name "$arch")
    stage="$work/$arch"
    runtime="$stage/runtime"
    mkdir "$stage"
    ln -s ../src "$stage/src"
    fingerprint=$(runtime_fingerprint "$arch")
    if [[ $arch == arm64 ]]; then
        archive=${LLMPOD_ARM64_RUNTIME_ARCHIVE:-}
    else
        archive=${LLMPOD_RUNTIME_ARCHIVE:-}
    fi
    if [[ -n $archive ]]; then
        archive=$(realpath -- "$archive")
        (cd "$(dirname "$archive")" && sha256sum -c "$(basename "$archive").sha256")
        tar -C "$stage" -xzf "$archive" runtime bin
        [[ $(<"$runtime/BUILD") == "$fingerprint" ]] || { echo "$arch 运行环境输入变化，请重新构建" >&2; exit 1; }
    else
        bash "$src/prepare-tools.sh" "$runtime" "$arch"
        if [[ $arch != "$host" ]]; then
            uv python install --install-dir "$cache" --no-bin "cpython-3.12.13-linux-$cpu-gnu"
        fi
        cp -a "$(python_dir "$cpu")" "$runtime/python"
        site="$runtime/python/lib/python3.12/site-packages"
        uv pip install --python "$builder_python" --link-mode copy --target "$site" \
            --python-platform "${cpu}-manylinux_2_31" --only-binary :all: -r "$work/node.txt" 'udocker==1.3.17'
        rm -r -- "$site/bin"
        for diff in "$src"/patches/*.patch; do
            patch --batch --forward --fuzz=0 -p1 -d "$site/udocker" < "$diff"
        done
        if [[ $arch == arm64 ]]; then
            # udocker 1.3.17 hardcodes Debian's x86 library paths even on ARM.
            sed -i 's/x86_64-linux-gnu/aarch64-linux-gnu/g' "$site"/udocker/{config,engine/nvidia}.py
        fi
        install -m644 "$src"/patches/*.py "$site/udocker/"

        # 显式添加源码，Node 的 -I 模式和独立 udocker 进程都能加载它。
        printf '%s\n' '../../../../../src' > "$site/llmpod.pth"
        install -Dm755 "$src/llmpod-node" "$stage/bin/llmpod-node"
        install -m644 llmpod/apps/node/native/launcher.py "$stage/bin/launcher.py"
        install -m644 llmpod/apps/node/native/cli.py "$stage/bin/native_cli.py"
        install -m644 llmpod/apps/node/native/state.py "$stage/bin/native_state.py"
        install -m755 "$src/udocker" "$runtime/tools/bin/udocker"
        (cd "$runtime/tools" && sha256sum bin/* lib/* *.tar.gz) > "$runtime/NOTICES/SHA256SUMS"
        printf '%s\n' "$fingerprint" > "$runtime/BUILD"
        archive="$stage/runtime.tar.gz"
        tar --sort=name --owner=0 --group=0 --numeric-owner --mtime=@0 -C "$stage" -cf - runtime bin | gzip -1n > "$archive"
    fi
    # 跨架构构建不执行目标二进制，检查解释器、工具及 Python 扩展的 ELF 架构。
    "$builder_python" -I -B - "$arch" "$runtime" <<'PYTHON'
from pathlib import Path
import sys
arch, runtime = sys.argv[1], Path(sys.argv[2])
machine = {"amd64": 62, "arm64": 183}[arch]
tools = runtime / "tools/lib"
for path in [runtime / "python/bin/python3", tools / "curl.bin", tools / "file.bin",
             *runtime.rglob("*.so"), *runtime.rglob("*.so.*")]:
    with path.open("rb") as stream:
        header = stream.read(20)
    if header[:6] != b"\x7fELF\x02\x01" or int.from_bytes(header[18:20], "little") != machine:
        raise SystemExit(f"{path} 与目标架构 {arch} 不匹配")
PYTHON
    if [[ $arch == "$host" ]]; then
        "$runtime/python/bin/python3" -I -B -c 'import llmpod,sys,importlib.metadata as m
import udocker.docker, udocker.container.structure, udocker.llmpod_transfer, udocker.llmpod_cache
from llmpod.apps.node.native.upgrade import NativeUpgrader
from llmpod.apps.node.native_upgrade import NativeUpgrader as LegacyUpgrader
from llmpod.apps.node.native_cli import ENTRY_PROGRAMS
assert LegacyUpgrader is NativeUpgrader and "native_cli.py" in ENTRY_PROGRAMS
assert llmpod.__version__ == sys.argv[1]
assert m.version("llmpod") == sys.argv[1].replace("-test",".dev0")
assert m.version("udocker") == "1.3.17"' "$version"
    fi
    local digest bundle marker=RUNTIME
    digest=$(sha256sum "$archive" | cut -d' ' -f1)
    bundle="llmpod-runtime-$digest-linux-$arch.tar.gz"
    if [[ "$archive" != "$out/$bundle" ]]; then install -m644 "$archive" "$out/$bundle"; fi
    if [[ $arch == arm64 ]]; then marker=RUNTIME.arm64; fi
    printf '%s\n' "$digest" > "$work/src/$marker"
    (cd "$out" && sha256sum "$bundle" | tee "$bundle.sha256")
}
# END RUNTIME

mkdir "$work/package"
tar --exclude='__pycache__' --exclude='*.py[co]' --exclude='llmpod/static' --exclude='.env*' \
    -cf - llmpod pyproject.toml LICENSE | tar -xf - -C "$work/package"
sed -i "s/^__version__ = .*/__version__ = \"$version\"/" "$work/package/llmpod/__init__.py"
sed -i "s/^version = .*/version = \"${version/-test/.dev0}\"/" "$work/package/pyproject.toml"
# 旧升级器会在候选源码中导入 native_upgrade，旧启动器还会校验 native_cli。
# 只在发行包里保留旧入口，安装脚本也可沿用原路径读取下载器。
node_src="$work/package/llmpod/apps/node"
printf '%s\n' 'from .native.upgrade import NativeUpgrader' > "$node_src/native_upgrade.py"
printf '%s\n' 'from .native.cli import ENTRY_PROGRAMS, check_program_paths' > "$node_src/native_cli.py"
cp "$node_src/native/runtime_download.sh" "$node_src/runtime_download.sh"
uv build --wheel --out-dir "$work/wheels" "$work/package"
uv pip install --python "$builder_python" --link-mode copy --target "$work/src" --no-deps "$work"/wheels/llmpod-*.whl
for f in "$work"/src/*.dist-info/{direct_url,uv_cache}.json; do
    if [[ -f $f ]]; then rm -- "$f"; fi
done
# Drop the corresponding RECORD entries too. Their hashes contain the build directory and timestamps.
sed -i -E '/\.dist-info\/(direct_url|uv_cache)\.json,/d' "$work"/src/*.dist-info/RECORD
printf '%s\n' "$version" > "$work/src/VERSION"
for arch in "${targets[@]}"; do build_runtime "$arch"; done
name="llmpod-node-$version-src.tar.gz"
tar --sort=name --owner=0 --group=0 --numeric-owner --mtime=@0 -C "$work" -cf - src | gzip -1n > "$work/$name"
install -m644 "$work/$name" "$out/"
cd "$out"
sha256sum "$name" | tee "$name.sha256"
