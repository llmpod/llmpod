#!/bin/bash
# 在 Ubuntu 24.04 amd64 构建共享运行环境和独立源码包。
set -euo pipefail
umask 022
[[ $# -ge 1 && $# -le 2 ]] || { echo "用法 $0 OUT [测试版本]" >&2; exit 2; }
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
# 复用同一份依赖和启动器，避免 wheel 元数据、时间戳等让每次发版都需要更新 runtime。
fingerprint=$(
    {
        grep -v '^#' "$work/node.txt"
        sed -n '/^# BEGIN RUNTIME$/,/^# END RUNTIME$/p' "$src/build.sh"
        cat scripts/udocker/{prepare-tools.sh,udocker,llmpod-node} llmpod/apps/node/native_{launcher,cli,state}.py
        sha256sum scripts/udocker/patches/*.{patch,py} /usr/share/ca-certificates/mozilla/*.crt
    } |
        sha256sum | cut -d' ' -f1
)
if [[ $1 == --fingerprint ]]; then echo "$fingerprint"; exit 0; fi
runtime="$work/runtime"
if [[ -n ${LLMPOD_RUNTIME_ARCHIVE:-} ]]; then
    archive=$(realpath -- "$LLMPOD_RUNTIME_ARCHIVE")
    (cd "$(dirname "$archive")" && sha256sum -c "$(basename "$archive").sha256")
    tar -C "$work" -xzf "$archive" runtime bin
    [[ $(<"$runtime/BUILD") == "$fingerprint" ]] || { echo '运行环境输入变化，请重新构建' >&2; exit 1; }
else
    bash "$src/prepare-tools.sh" "$runtime"
    cache=${XDG_CACHE_HOME:-$HOME/.cache}/llmpod/python
    uv python install --install-dir "$cache" --no-bin 3.12.13
    cp -a "$cache/cpython-3.12.13-linux-x86_64-gnu" "$runtime/python"
    site="$runtime/python/lib/python3.12/site-packages"
    uv pip install --python "$runtime/python/bin/python3" --link-mode copy --target "$site" --python-platform x86_64-manylinux_2_31 --only-binary :all: -r "$work/node.txt" 'udocker==1.3.17'
    rm -r -- "$site/bin"
    for diff in "$src"/patches/*.patch; do
        patch --batch --forward --fuzz=0 -p1 -d "$site/udocker" < "$diff"
    done
    install -m644 "$src"/patches/*.py "$site/udocker/"
    "$runtime/python/bin/python3" -I -B -c 'import udocker.docker, udocker.container.structure, udocker.llmpod_transfer, udocker.llmpod_cache'

    # 显式添加源码，Node 的 -I 模式和独立 udocker 进程都能加载它。
    printf '%s\n' '../../../../../src' > "$site/llmpod.pth"
    install -Dm755 "$src/llmpod-node" "$work/bin/llmpod-node"
    install -m644 llmpod/apps/node/native_launcher.py "$work/bin/launcher.py"
    install -m644 llmpod/apps/node/native_cli.py "$work/bin/native_cli.py"
    install -m644 llmpod/apps/node/native_state.py "$work/bin/native_state.py"
    install -m755 "$src/udocker" "$runtime/tools/bin/udocker"
    (cd "$runtime/tools" && sha256sum bin/* lib/* *.tar.gz) > "$runtime/NOTICES/SHA256SUMS"
    printf '%s\n' "$fingerprint" > "$runtime/BUILD"
    archive="$work/runtime.tar.gz"
    tar --sort=name --owner=0 --group=0 --numeric-owner --mtime=@0 -C "$work" -cf - runtime bin | gzip -1n > "$archive"
fi
# END RUNTIME
digest=$(sha256sum "$archive" | cut -d' ' -f1)
bundle="llmpod-runtime-$digest-linux-amd64.tar.gz"
if [[ "$archive" != "$out/$bundle" ]]; then install -m644 "$archive" "$out/$bundle"; fi

mkdir "$work/package"
tar --exclude='__pycache__' --exclude='*.py[co]' --exclude='llmpod/static' --exclude='.env*' \
    -cf - llmpod pyproject.toml LICENSE | tar -xf - -C "$work/package"
sed -i "s/^__version__ = .*/__version__ = \"$version\"/" "$work/package/llmpod/__init__.py"
sed -i "s/^version = .*/version = \"${version/-test/.dev0}\"/" "$work/package/pyproject.toml"
uv build --wheel --out-dir "$work/wheels" "$work/package"
uv pip install --python "$runtime/python/bin/python3" --link-mode copy --target "$work/src" --no-deps "$work"/wheels/llmpod-*.whl
for f in "$work"/src/*.dist-info/{direct_url,uv_cache}.json; do
    if [[ -f $f ]]; then rm -- "$f"; fi
done
# Drop the corresponding RECORD entries too. Their hashes contain the build directory and timestamps.
sed -i -E '/\.dist-info\/(direct_url|uv_cache)\.json,/d' "$work"/src/*.dist-info/RECORD
printf '%s\n' "$version" > "$work/src/VERSION"
printf '%s\n' "$digest" > "$work/src/RUNTIME"
"$runtime/python/bin/python3" -I -B -c 'import llmpod,sys,importlib.metadata as m
from llmpod.apps.node.native_upgrade import NativeUpgrader
assert llmpod.__version__ == sys.argv[1]
assert m.version("llmpod") == sys.argv[1].replace("-test",".dev0")
assert m.version("udocker") == "1.3.17"' "$version"
name="llmpod-node-$version-src.tar.gz"
tar --sort=name --owner=0 --group=0 --numeric-owner --mtime=@0 -C "$work" -cf - src | gzip -1n > "$work/$name"
install -m644 "$work/$name" "$out/"
cd "$out"
for file in "$bundle" "$name"; do sha256sum "$file" | tee "$file.sha256"; done
