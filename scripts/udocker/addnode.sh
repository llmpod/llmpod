#!/bin/bash
# Manager renders this script only for deployer=udocker.
set -euo pipefail
umask 077
fail() { echo "$*" >&2; exit 1; }
[[ $(uname -sm) == 'Linux x86_64' ]] || fail '此包仅支持 Linux x86_64。'
root=${LLMPOD_HOME:-/opt/llmpod}
if (( EUID != 0 )) && [[ -z ${LLMPOD_HOME:-} && ! -e $root && ! -w /opt && ${HOME:-} == /* && -w $HOME ]]; then
    root="$HOME/llmpod"
    echo "/opt 不可写，将安装到 $root，请确认该目录可持久保存。"
fi
[[ $root == /* && ! -L $root ]] || fail '请使用绝对路径且不要将安装目录设为符号链接。'
mkdir -p -- "$root" && cd -P -- "$root" || fail '请用 LLMPOD_HOME 指定可写、可执行的持久目录。'
export LLMPOD_HOME="$PWD"
[[ $PWD != / ]] || fail '请使用独立安装目录。'
for item in src runtime bin tmp tmp/install data .env; do
    [[ ! -L $item ]] || fail "拒绝使用符号链接 $item"
done
# Check before replacing even the root entry or recovering an interrupted rename.
protect_path() {
    case "$1/" in
        "$PWD/src/"*|"$PWD/runtime/"*|"$PWD/bin/"*|"$PWD/tmp/install/"*)
            fail "程序目录下有挂载点或数据目录 $1，取消安装。" ;;
    esac
}
while read -r _ _ _ _ mount _; do
    printf -v mount '%b' "$mount"
    protect_path "$mount"
done < /proc/self/mountinfo
for item in "${LLMPOD_MODEL_STORE_DIR:-models}" models udocker logs; do
    path=$(realpath -m -- "$item") || fail "无法解析数据目录 $item"
    protect_path "$path"
done
# Refuse an unrelated directory before writing a launcher, lock or staging area.
if [[ ${LLMPOD_REFRESH_RUNTIME:-0} == 1 && ! -f tmp/install/pending ]]; then
    [[ -f src/llmpod/apps/node/app.py && -f runtime/ID && -f src/RUNTIME && -f .env ]] ||
        fail '无法确认已有 LLMPod 安装，取消替换。'
    [[ $(<runtime/ID) =~ ^[0-9a-f]{64}$ && $(<src/RUNTIME) == "$(<runtime/ID)" ]] ||
        fail '运行环境与源码不匹配，取消替换。'
fi
installer=(/bin/bash -s -- current)
if (( EUID == 0 )); then
    # Keep the privileged entry outside all user-replaceable program paths.
    # Sticky bit allows src/runtime renames but protects the root-owned bin.
    [[ -O . && $PWD != / ]] || fail '请用目录属主安装，或为 root 指定独立空目录。'
    if [[ -e bin || -L bin ]]; then
        [[ -d bin && ! -L bin && -O bin && $(stat -c %a bin) == 755 && -f bin/.dedicated && $(stat -c %a .) == 1770 ]] ||
            fail '检测到其他安装，请使用原安装用户，或用 LLMPOD_HOME 指定新目录。'
    else
        for item in .[!.]* ..?* *; do
            [[ ! -e $item && ! -L $item || $item == models || $item == lost+found ]] ||
                fail 'root 首次安装需要独立空目录，可用 LLMPOD_HOME 指定。'
        done
    fi
    command -v setpriv >/dev/null || fail '缺少 setpriv，请从普通用户终端运行引导命令。'
    if ! id -u llmpod >/dev/null 2>&1; then
        useradd --system --user-group --no-create-home --home-dir "$PWD/data/home" --shell /usr/sbin/nologin llmpod ||
            fail '无法创建 llmpod 账号，请从普通用户终端安装。'
    fi
    [[ $(id -u llmpod) != 0 && $(id -g llmpod) != 0 && $(id -gn llmpod) == llmpod ]] ||
        fail '需要独立的非 root 用户和同名组 llmpod。'
    if [[ ! -d bin ]]; then
        mkdir -m755 bin
        touch bin/.dedicated
        if ! chgrp llmpod . || ! chmod 1770 .; then
            unlink bin/.dedicated
            rmdir bin
            fail '目录不能调整属组或权限，请使用可写目录和普通用户。'
        fi
    fi
    # Render only the trusted launcher. Never persist the bootstrap token here.
    entry=$(mktemp bin/.entry.XXXXXXXX)
    cat > "$entry" <<'LLMPOD_ROOT_ENTRY'
{{root_launcher}}
LLMPOD_ROOT_ENTRY
    chmod 755 "$entry"
    mv -T "$entry" bin/llmpod-node
    installer=("$PWD/bin/llmpod-node" --install)
elif [[ -f bin/.dedicated ]]; then
    installer=("$PWD/bin/llmpod-node" --install)
fi

# The bootstrap command itself is delivered on stdin. Supply the remaining
# script on a new stdin, keeping all tokens out of argv and the environment.
exec "${installer[@]}" <<'LLMPOD_INSTALL'
set -euo pipefail
umask 077
fail() { echo "$*" >&2; exit 1; }
(( EUID != 0 )) || fail '无法切换到普通运行用户。'
cd -- "$LLMPOD_HOME" || fail '运行用户无法进入安装目录，请检查各级父目录的执行权限。'
[[ -w . && -x . ]] || fail '请用 LLMPOD_HOME 指定可写、可执行的持久目录。'
[[ ! -d data || -O data ]] || fail '现有节点数据属于其他用户，请使用原安装账号。'
programs=(src runtime bin)
entry=bin/llmpod-node
if [[ $1 == dedicated ]]; then
    programs=(src runtime)
    entry=runtime/bin/llmpod-node
    mkdir -p "$HOME"
fi
echo "LLMPod 安装目录 $LLMPOD_HOME，运行 UID $EUID"
version='{{node_version}}'
base='{{release_url}}'
refresh=${LLMPOD_REFRESH_RUNTIME:-0}
model_store_dir=${LLMPOD_MODEL_STORE_DIR:-}
[[ $model_store_dir != *$'\n'* ]] || fail 'LLMPOD_MODEL_STORE_DIR 不能包含换行'
[[ ! -L current && ! -L supervisor ]] || fail '检测到旧实验包，请保留原卷并先迁移，不能原地覆盖。'
mkdir -p data tmp
exec 9>>data/launcher.lock
if ! flock -n 9; then
    if [[ ${LLMPOD_REFRESH_RUNTIME:-0} == 1 ]]; then
        fail '节点或推理进程仍在占用安装目录，请先停止节点后再更新运行环境。'
    fi
    fail '节点正在运行。日常升级请使用管理端的升级按钮。'
fi
start_node() {
    printf '管理命令 %q --help\n' "$LLMPOD_HOME/bin/llmpod-node"
    exec 9>&-
    exec "$LLMPOD_HOME/bin/llmpod-node" start
}

# Recover an interruption during an explicit offline reinstall before checking the entry.
restore_install() {
    local name
    [[ -f tmp/install/pending ]] || return 0
    for name in "${programs[@]}"; do
        if [[ -d tmp/install/old/$name ]]; then
            if [[ -d $name ]]; then mv -T "$name" "tmp/install/failed-$name"; fi
            mv -T "tmp/install/old/$name" "$name"
        elif [[ -e tmp/install/absent-$name && -d $name ]]; then
            mv -T "$name" "tmp/install/failed-$name"
        fi
    done
    unlink tmp/install/pending
}
if [[ -e tmp/install ]]; then
    [[ -d tmp/install && -O tmp/install && -f tmp/install/.llmpod && ! -L tmp/install/old ]] ||
        fail '暂存目录不属于 LLMPod，取消安装。'
    restore_install
fi
check_install() {
    local item id
    [[ -x $entry && ! -L $entry && -f .env && -f src/llmpod/apps/node/app.py &&
       -f src/VERSION && -f src/RUNTIME && -f runtime/ID && -x runtime/python/bin/python3 &&
       -f ${entry%/*}/launcher.py && -f runtime/BUILD && -x runtime/tools/bin/udocker ]] ||
        fail '无法确认已有 LLMPod 安装，取消替换。'
    id=$(<runtime/ID)
    [[ $id =~ ^[0-9a-f]{64}$ && $(<src/RUNTIME) == "$id" ]] ||
        fail '运行环境与源码不匹配，取消替换。'
    for item in "${programs[@]}"; do
        [[ -O $item && -d $item && ! -L $item ]] || fail "安装目录属主或类型异常 $item"
    done
    # Only the distribution's program entries may be replaced.
    shopt -s dotglob nullglob
    for item in src/* runtime/* "${entry%/*}"/*; do
        case "$item" in
            src/.lock|src/VERSION|src/RUNTIME|src/llmpod|src/llmpod-*.dist-info|\
            runtime/ID|runtime/BUILD|runtime/NOTICES|runtime/python|runtime/tools|\
            "$entry"|"${entry%/*}/launcher.py"|"${entry%/*}/native_cli.py") ;;
            runtime/bin) [[ $entry == runtime/bin/* ]] || fail "存在非程序文件 $item" ;;
            *) fail "存在非程序文件 $item，取消替换。" ;;
        esac
    done
    shopt -u dotglob nullglob
}
write_config() {
    if [[ -f data/decommissioned && ! -s data/node_id ]]; then
        echo '已注销，将使用新引导命令重新登记。'
    elif [[ -e .env ]]; then
        # Migrate an existing installation without rotating its registration.
        if [[ $refresh == 1 ]] && ! grep -q '^LLMPOD_UDOCKER_MODEL_ROOT=' .env; then
            cat >> .env <<'LLMPOD_MODEL_ROOT'

LLMPOD_UDOCKER_MODEL_ROOT={{model_dir}}
LLMPOD_MODEL_ROOT
        fi
        if [[ -n ${model_store_dir:-} ]] && ! grep -q '^LLMPOD_MODEL_STORE_DIR=' .env; then
            printf 'LLMPOD_MODEL_STORE_DIR=%s\n' "$model_store_dir" >> .env
        fi
        return
    fi
    local config
    config=$(mktemp data/.node-env.XXXXXXXX)
    cat > "$config" <<'LLMPOD_CONFIG'
LLMPOD_NODE_MANAGER_URL={{manager_ws_url}}
LLMPOD_NODE_NETWORK_MODE={{network_mode}}
LLMPOD_NODE_CLUSTER_ID={{cluster_id}}
LLMPOD_NODE_TOKEN={{node_token}}
LLMPOD_NODE_BOOTSTRAP_TOKEN={{bootstrap_token}}
LLMPOD_NODE_ADVERTISE_IP={{node_ip}}
LLMPOD_NODE_RELEASE_URL={{release_url}}
LLMPOD_UDOCKER_MODEL_ROOT={{model_dir}}
LLMPOD_CONFIG
    if [[ -n ${model_store_dir:-} ]]; then
        printf 'LLMPOD_MODEL_STORE_DIR=%s\n' "$model_store_dir" >> "$config"
    fi
    if [[ -f .env ]]; then
        # Keep local tuning, drop only the previous registration's settings.
        sed -E '/^(LLMPOD_NODE_(MANAGER_URL|NETWORK_MODE|CLUSTER_ID|TOKEN|BOOTSTRAP_TOKEN|ADVERTISE_IP|RELEASE_URL|ID)|LLMPOD_UDOCKER_MODEL_ROOT)=/d' .env >> "$config"
    fi
    if [[ -n ${model_store_dir:-} ]]; then
        # 引导时指定的模型卷写入 .env，后续 llmpod-node start 不必依赖当前 shell 环境。
        awk -v key='LLMPOD_MODEL_STORE_DIR=' 'index($0, key) != 1' "$config" > "$config.tmp"
        printf 'LLMPOD_MODEL_STORE_DIR=%s\n' "$model_store_dir" >> "$config.tmp"
        mv -T "$config.tmp" "$config"
    fi
    mv -T "$config" .env
    if [[ -f data/decommissioned ]]; then unlink data/decommissioned; fi
}
if [[ -x $entry && $refresh != 1 ]]; then
    if [[ -f data/decommissioned ]]; then check_install; write_config; fi
    start_node
fi
if [[ $refresh == 1 ]]; then
    check_install
    [[ ! -e data/upgrade-pending.json && ! -e data/upgrade-request.json ]] || fail '请先启动节点完成上次升级恢复。'
elif [[ -e src || -e runtime || ( $1 != dedicated && -e bin ) ]]; then
    fail '安装目录已有程序文件，请先检查目录。'
fi

# All extraction takes place in a private staging directory. Only program
# directories are moved. Never replace the mount root or a model/data directory.
if [[ -d tmp/install ]]; then rm -r -- tmp/install; fi
mkdir -m700 tmp/install
touch tmp/install/.llmpod
mkdir -m700 -p tmp/install/{new,old} udocker models logs
trap 'restore_install' EXIT
fetch() {
    local ca=()
    if [[ -n ${LLMPOD_NODE_RELEASE_CA:-} ]]; then ca=(--cacert "$LLMPOD_NODE_RELEASE_CA"); fi
    curl --proto '=https' --fail --silent --show-error --retry 2 --connect-timeout 15 --max-time 900 \
        "${ca[@]}" "$base/$1" -o "tmp/install/$1"
}
unpack() {
    local file=$1 digest=$2
    [[ $digest =~ ^[0-9a-f]{64}$ ]] || fail '无效的 SHA-256'
    fetch "$file"
    (cd tmp/install && printf '%s  %s\n' "$digest" "$file" | sha256sum -c -)
    tar --no-same-owner -xzf "tmp/install/$file" -C tmp/install/new
}
code="llmpod-node-$version-src.tar.gz"
fetch "$code.sha256"
read -r sha _ < "tmp/install/$code.sha256"
unpack "$code" "$sha"
[[ $(<tmp/install/new/src/VERSION) == "$version" ]] || fail '源码版本不一致'
runtime_id=$(<tmp/install/new/src/RUNTIME)
[[ $runtime_id =~ ^[0-9a-f]{64}$ ]] || fail '无效的运行环境版本'
unpack "llmpod-runtime-$runtime_id-linux-amd64.tar.gz" "$runtime_id"
printf '%s\n' "$runtime_id" > tmp/install/new/runtime/ID
(
    cd tmp/install/new
    bash -n bin/llmpod-node
    [[ -x bin/llmpod-node && -f bin/launcher.py && -f bin/native_cli.py ]] || fail '缺少管理程序'
    runtime/python/bin/python3 -I -B -c 'import sys, llmpod, udocker
from llmpod.apps.node.app import main
if llmpod.__version__ != sys.argv[1]: raise SystemExit("源码版本不匹配")' "$version"
)
if [[ $1 == dedicated ]]; then mv -T tmp/install/new/bin tmp/install/new/runtime/bin; fi
if [[ $refresh == 1 ]]; then
    tmp/install/new/runtime/python/bin/python3 -I -B - <<'PY'
from pathlib import Path
from llmpod.apps.node.deployers.udocker import _Run, _running
for path in Path("udocker/.llmpod/workloads").glob("*/run.json"):
    if _running(_Run.model_validate_json(path.read_bytes())):
        raise SystemExit("请先停止推理实例，再更新运行环境。")
PY
    check_install
fi
touch tmp/install/pending
for name in "${programs[@]}"; do
    if [[ -d $name ]]; then mv -T "$name" "tmp/install/old/$name"; else touch "tmp/install/absent-$name"; fi
    mv -T "tmp/install/new/$name" "$name"
done
write_config
unlink tmp/install/pending
trap - EXIT
rm -r -- tmp/install
echo "LLMPod Node $version 已安装到 $LLMPOD_HOME"
start_node
LLMPOD_INSTALL
