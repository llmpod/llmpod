#!/bin/bash
# Manager renders this script for udocker and the native branch of auto.
set -euo pipefail
umask 077
fail() { echo "$*" >&2; exit 1; }
[[ $(uname -s) == Linux ]] || fail '此包仅支持 Linux。'
case "$(uname -m)" in
    x86_64) export LLMPOD_RUNTIME_ARCH=amd64 LLMPOD_RUNTIME_MARKER=RUNTIME ;;
    aarch64|arm64) export LLMPOD_RUNTIME_ARCH=arm64 LLMPOD_RUNTIME_MARKER=RUNTIME.arm64 ;;
    *) fail '此包仅支持 Linux x86_64 和 ARM64。' ;;
esac
for bin in curl tar gzip sha256sum flock realpath df awk; do
    command -v "$bin" >/dev/null 2>&1 || fail "缺少命令 $bin"
done
root=${LLMPOD_HOME:-/opt/llmpod}
if (( EUID != 0 )) && [[ -z ${LLMPOD_HOME:-} && ! -e $root && ! -w /opt && ${HOME:-} == /* && -w $HOME ]]; then
    root="$HOME/llmpod"
    echo "/opt 不可写，将安装到 $root，请确认该目录可持久保存。"
fi
repo=${LLMPOD_UDOCKER_REPO_DIR:-}
models=${LLMPOD_MODEL_STORE_DIR:-}
saved() { sed -n "s/^$1=//p" "$root/.env" | tail -1; }
# A first download can fail before .env is written. Only trust the
# installer's private staging area together with its unregistered data.
unfinished_install() {
    local item
    [[ ! -e $root/data/node_id && -f $root/data/launcher.lock && -f $root/tmp/install/.llmpod &&
       -d $root/tmp/install/new && -d $root/tmp/install/old ]] || return 1
    for item in data data/launcher.lock tmp tmp/install tmp/install/{.llmpod,new,old}; do
        [[ ! -L $root/$item ]] || return 1
    done
    for item in "$root"/{.[!.]*,..?*,*}; do
        [[ -e $item || -L $item ]] || continue
        [[ -d $item && ! -L $item ]] || return 1
        case "$item" in
            "$root"/data|"$root"/tmp|"$root"/logs|"$root"/lost+found) ;;
            "$root"/bin) [[ -f $item/.dedicated ]] || return 1 ;;
            *)
                # 本次菜单改过镜像或模型目录时，保留上次尝试创建的目录。
                [[ $store/ == "$item/"* || $model/ == "$item/"* ||
                   ${previous_store:-}/ == "$item/"* || ${previous_model:-}/ == "$item/"* ]] || return 1 ;;
        esac
    done
}
paths() {
    [[ $root == /* && $root != / && ! -L $root ]] || return 1
    store=${repo:-$root/udocker}
    model=${models:-$root/models}
    if [[ -e $root/.env ]]; then
        [[ -f $root/.env && ! -L $root/.env && -d $root/data && -f $root/data/launcher.lock ]] || return 1
        local old_repo old_models
        old_repo=$(saved LLMPOD_UDOCKER_REPO_DIR)
        old_models=$(saved LLMPOD_MODEL_STORE_DIR)
        store=${repo:-${old_repo:-$root/udocker}}
        model=${models:-${old_models:-$root/models}}
        if [[ -s $root/data/node_id ]]; then
            echo "检测到已有节点，将核对身份并复用 $root。"
        else
            echo "保留模型和镜像，重新下载节点程序。"
        fi
    elif [[ -f $root/data/decommissioned && ! -L $root/data/decommissioned &&
            -f $root/data/launcher.lock && ! -L $root/data/launcher.lock && ! -L $root/data &&
            ! -e $root/data/node_id && ! -e $root/src && ! -e $root/runtime ]]; then
        echo "检测到已注销的安装，保留已有数据并重新登记节点。"
    elif [[ -d $root && ! -f $root/tmp/install/pending && ${LLMPOD_REFRESH_RUNTIME:-0} != 1 ]]; then
        if unfinished_install; then
            echo "检测到未完成的安装，将在 $root 重新下载安装包。"
        else
            for item in "$root"/{.[!.]*,..?*,*}; do
                [[ ! -e $item && ! -L $item || $item == "$root/models" || $item == "$root/lost+found" ]] || return 1
            done
        fi
    fi
    local path parent options
    for path in "$root" "$store" "$model"; do
        [[ $path == /* && $path != *[$'\n\r:']* && $path != / && $(realpath -m -- "$path") == "$path" ]] || return 1
        parent=$path
        while [[ ! -e $parent ]]; do parent=$(dirname -- "$parent"); done
        [[ -d $parent && -x $parent ]] || { echo "无法进入目录 $parent" >&2; return 1; }
        if [[ $path != "$model" ]] && command -v findmnt > /dev/null; then
            options=$(findmnt -n -o VFS-OPTIONS -T "$parent" 2>/dev/null || :)
            [[ ,$options, != *,noexec,* ]] || { echo "目录 $path 禁止执行程序（noexec）。" >&2; return 1; }
        fi
        if [[ $path == "$root" && -e $root/.env && ! -f $root/tmp/install/pending ]]; then
            if [[ -s $root/data/node_id ]]; then
                [[ $(saved LLMPOD_NODE_MANAGER_URL) == '{{manager_ws_url}}' && $(saved LLMPOD_NODE_CLUSTER_ID) == '{{cluster_id}}' ]] ||
                    { echo '已有节点属于其他 Manager 或集群。' >&2; return 1; }
            fi
        fi
        # 已有模型允许只读挂载。降权后由实际运行用户再次检查下载条件。
        if [[ $path == "$model" && -d $model ]]; then
            [[ -r $model ]] || { echo "模型目录不可读 $model" >&2; return 1; }
            [[ -w $model && $EUID != 0 ]] || continue
        fi
        [[ -w $parent ]] || { echo "目录不可写 $parent" >&2; return 1; }
        [[ $(df -Pk "$parent" | awk 'END {print $4}') -gt 0 ]] || { echo "空间不足 $path（所在目录 $parent）" >&2; return 1; }
    done
    for path in "$store" "$model"; do
        case "$path/" in
            "$root/src/"*|"$root/runtime/"*|"$root/bin/"*|"$root/tmp/"*|"$root/data/"*)
                echo "程序目录下有数据目录 $path" >&2; return 1 ;;
        esac
    done
    [[ $root/ != "$store/"* && $root/ != "$model/"* && $store/ != "$model/"* && $model/ != "$store/"* ]]
}
NODE_NAME=${LLMPOD_NODE_NAME:-$(hostname)}
NODE_IP='{{node_ip}}'
NODE_IP=${NODE_IP:-${LLMPOD_NODE_ADVERTISE_IP:-}}
CLUSTER_ID='{{cluster_id}}'
NETWORK_MODE='{{network_mode}}'
ALTERNATE_TOKEN='{{alternate_token}}'
CPU_ONLY=0
{{addnode_ui}}
if [[ -n ${LLMPOD_NODE_RELEASE_CA:-} ]]; then
    ca=$(realpath -e -- "$LLMPOD_NODE_RELEASE_CA") || fail '找不到 LLMPOD_NODE_RELEASE_CA 指定的 CA 文件。'
    [[ -f $ca && $ca != *[$'\n\r']* && $ca != *' #'* && $ca != *'${'* ]] ||
        fail '请指定可写入配置的 CA 文件路径。'
    export LLMPOD_NODE_RELEASE_CA=$ca
fi
interactive=0 recovering=0 previous_store='' previous_model=''
if [[ -t 1 && -z ${LLMPOD_BOOTSTRAP_ASSUME_YES:-} ]] && { exec 3<>/dev/tty; } 2>/dev/null; then
    interactive=1
fi
configure_installation() {
    if (( interactive )); then
        echo '请选择可持久保存的目录。'
        store=${repo:-$root/udocker}
        model=${models:-$root/models}
        paths || echo "请检查目录 $root 和安装身份。" >&2
        while :; do
            recovering=0
            if [[ -s $root/data/node_id && -f $root/.env && ! -L $root/.env ]]; then
                echo '已有节点沿用登记时的身份和接入配置。'
                recovering=1
                NETWORK_MODE=$(saved LLMPOD_NODE_NETWORK_MODE)
                NETWORK_MODE=${NETWORK_MODE:-direct}
                NODE_NAME=$(saved LLMPOD_NODE_NAME)
                NODE_NAME=${NODE_NAME:-$(hostname)}
                NODE_IP=$(saved LLMPOD_NODE_ADVERTISE_IP)
            fi
            ui_run udocker "$recovering" <&3
            repo=$store models=$model
            if paths; then break; fi
            echo "目录冲突或不可用，请检查绝对路径和安装身份 $root。" >&2
        done
    else
        paths || fail "目录冲突或不可用，请检查绝对路径和安装身份 $root。"
    fi
    [[ $NODE_NAME =~ ^[a-zA-Z0-9][a-zA-Z0-9._-]{0,254}$ ]] || fail '节点名称格式无效。'
    valid_ipv4 "$NODE_IP" || fail '请在引导命令中传入有效的 node_ip=<本机互联IPv4>，设置 LLMPOD_NODE_ADVERTISE_IP，或在菜单中选择。'
    export LLMPOD_INSTALL_NAME=$NODE_NAME LLMPOD_INSTALL_IP=$NODE_IP
    export LLMPOD_INSTALL_MODE=$NETWORK_MODE LLMPOD_INSTALL_CPU=$CPU_ONLY
    export LLMPOD_UDOCKER_REPO_DIR="$store" LLMPOD_MODEL_STORE_DIR="$model"
    [[ $root == /* && ! -L $root ]] || fail '请使用绝对路径且不要将安装目录设为符号链接。'
}
# New intermediate directories must be traversable after dropping root.
# Keep the leaf private and leave every existing parent untouched.
make_path() (
    if (( EUID == 0 )); then umask 066; fi
    mkdir -p -m700 -- "$1"
)
prepare_installation() {
    make_path "$root" && cd -P -- "$root" || fail '请用 LLMPOD_HOME 指定可写、可执行的持久目录。'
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
    for item in "${LLMPOD_MODEL_STORE_DIR:-models}" "$store" models udocker logs; do
        path=$(realpath -m -- "$item") || fail "无法解析数据目录 $item"
        protect_path "$path"
    done
    # Refuse an unrelated directory before writing a launcher, lock or staging area.
    if [[ ${LLMPOD_REFRESH_RUNTIME:-0} == 1 && ! -f tmp/install/pending ]]; then
        [[ -f src/llmpod/apps/node/app.py && -f runtime/ID && -f src/$LLMPOD_RUNTIME_MARKER && -f .env ]] ||
            fail '无法确认已有 LLMPod 安装，取消替换。'
        [[ $(<runtime/ID) =~ ^[0-9a-f]{64}$ && $(<src/$LLMPOD_RUNTIME_MARKER) == "$(<runtime/ID)" ]] ||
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
            account=(--user-group)
            if [[ -d data ]]; then
                uid=$(stat -c %u data)
                gid=$(stat -c %g .)
                [[ $uid != 0 && $gid != 0 && $gid == "$(stat -c %g data)" ]] || fail '无法核实原 UID/GID。'
                if getent passwd "$uid" || getent group "$gid" || getent group llmpod; then fail '原 UID/GID 已被占用。'; fi
                groupadd --system --gid "$gid" llmpod
                account=(--uid "$uid" --gid "$gid")
            fi
            useradd --system "${account[@]}" --no-create-home --home-dir "$PWD/data/home" --shell /usr/sbin/nologin llmpod ||
                fail '无法创建 llmpod 账号，请从普通用户终端安装。'
        fi
        [[ $(id -u llmpod) != 0 && $(id -g llmpod) != 0 && $(id -gn llmpod) == llmpod ]] ||
            fail '需要独立的非 root 用户和同名组 llmpod。'
        if [[ -d bin && -s data/node_id && ( ! -d $store || ! -d $model ) ]]; then
            fail '原数据目录不存在，请检查镜像和模型卷挂载。'
        fi
        if [[ ! -d bin ]]; then
            mkdir -m755 bin
            touch bin/.dedicated
            if ! chgrp llmpod . || ! chmod 1770 .; then
                unlink bin/.dedicated
                rmdir bin
                fail '目录不能调整属组或权限，请使用可写目录和普通用户。'
            fi
        fi
        for path in "$store" "$model"; do
            if [[ ! -e $path && $path != "$PWD/"* ]]; then
                make_path "$path"
                chown llmpod:llmpod -- "$path" || fail "无法设置目录属主 $path"
            fi
        done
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
    # PID 1 must still become the foreground node. Otherwise the original installer
    # can publish the command after the unprivileged installation succeeds.
    if (( $$ == 1 )); then installer=(exec "${installer[@]}"); fi
}

while :; do
    configure_installation
    prepare_installation
    if "${installer[@]}" 3>&- <<'LLMPOD_INSTALL'
set -euo pipefail
umask 077
fail() { echo "$*" >&2; exit 1; }
(( EUID != 0 )) || fail '无法切换到普通运行用户。'
path_error() { echo "$*" >&2; exit 84; }
cd -- "$LLMPOD_HOME" || path_error "运行用户无法进入 $LLMPOD_HOME，请检查各级父目录的执行权限。"
[[ -w . && -x . ]] || path_error "运行用户无法写入 $LLMPOD_HOME，请检查目录权限。"
if [[ -n ${LLMPOD_NODE_RELEASE_CA:-} && ! -r $LLMPOD_NODE_RELEASE_CA ]]; then
    fail "运行用户无法读取 CA 文件 $LLMPOD_NODE_RELEASE_CA"
fi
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
# 未登记或旧版本已注销的节点始终拉取当前发布，即使版本号相同。
if [[ -x $entry && ! -s data/node_id ]]; then refresh=1; fi
step() { printf '[%s/5] %s\n' "$1" "$2"; }
if [[ -x $entry && $refresh != 1 || -f tmp/install/pending ]]; then
    echo "检查已有安装和运行权限"
else
    step 1 "检查安装目录和运行权限"
fi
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
repo=$LLMPOD_UDOCKER_REPO_DIR
[[ ! -e data/decommission-pending ]] || fail "节点注销尚未完成，请先恢复原节点完成清理。"
if [[ -s data/node_id ]]; then
    grep -Fxq 'LLMPOD_NODE_CLUSTER_ID={{cluster_id}}' .env &&
        grep -Fxq 'LLMPOD_NODE_MANAGER_URL={{manager_ws_url}}' .env || fail '原节点属于其他 Manager 或集群。'
    for path in "$repo" "$model_store_dir"; do
        [[ -d $path ]] || fail "未找到原数据目录，请检查挂载 $path"
    done
    export LLMPOD_NODE_RECOVER=1
fi
if [[ -e .env ]]; then
    for var in LLMPOD_UDOCKER_REPO_DIR LLMPOD_MODEL_STORE_DIR; do
        saved=$(sed -n "s/^$var=//p" .env | tail -1)
        [[ ! $saved || $saved == "${!var}" ]] || fail "已有节点的数据目录不一致 $saved"
    done
fi
check_fs() (
    # 在临时子目录中实测写入和执行，不修改用户数据。
    testdir=$(mktemp -d "$1/.llmpod-check.XXXXXXXX") || path_error "运行用户无法写入 $1"
    trap 'rm -r -- "$testdir"' EXIT
    printf '#!/bin/sh\nexit 0\n' > "$testdir/run" && chmod 700 "$testdir/run" && "$testdir/run" ||
        path_error "无法在 $1 写入或执行程序，请检查空间及执行权限。"
    if [[ $1 == "$repo" ]]; then
        ln -s run "$testdir/tag:latest" && "$testdir/tag:latest" ||
            path_error "镜像目录 $1 不支持软链接或含冒号的文件名。"
    fi
)
check_filesystems() {
    local path
    for path in "$repo" "$model_store_dir"; do
        mkdir -p -- "$path" || path_error "运行用户无法创建目录 $path"
    done
    [[ -x $model_store_dir && -r $model_store_dir ]] || path_error "无法读取模型目录 $model_store_dir"
    if [[ -w $model_store_dir ]]; then
        [[ $(df -Pk "$model_store_dir" | awk 'END {print $4}') -gt 0 ]] ||
            path_error "模型目录 $model_store_dir 空间不足，无法下载模型。"
    else
        echo "模型目录只读，无法下载新模型 $model_store_dir"
    fi
    check_fs "$PWD"
    check_fs "$repo"
}
export LLMPOD_REPROBE=1
start_node() {
    printf '管理命令 %q --help\n' "$LLMPOD_HOME/bin/llmpod-node"
    exec 9>&-
    # 新登记的配置由 .env 统一提供，避免调用者的旧环境覆盖终端选择。
    unset LLMPOD_INSTALL_MODE LLMPOD_INSTALL_NAME LLMPOD_INSTALL_IP LLMPOD_INSTALL_CPU
    unset LLMPOD_AUTO_MENU LLMPOD_MENU_CPU_REASON LLMPOD_NODE_ADVERTISE_IP
    if [[ ! -s data/node_id ]]; then
        unset LLMPOD_NODE_NAME LLMPOD_NODE_NETWORK_MODE LLMPOD_NODE_CPU_ONLY
    fi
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
    [[ -d tmp/install && -O tmp/install && -f tmp/install/.llmpod && -O tmp/install/.llmpod &&
       ! -L tmp/install/.llmpod && ! -L tmp/install/old ]] ||
        fail '暂存目录不属于 LLMPod，取消安装。'
    restore_install
fi
check_install() {
    local item id
    [[ -x $entry && ! -L $entry && -f .env && -f src/llmpod/apps/node/app.py &&
       -f src/VERSION && -f src/$LLMPOD_RUNTIME_MARKER && -f runtime/ID && -x runtime/python/bin/python3 &&
       -f ${entry%/*}/launcher.py && -f runtime/BUILD && -x runtime/tools/bin/udocker ]] ||
        fail '无法确认已有 LLMPod 安装，取消替换。'
    id=$(<runtime/ID)
    [[ $id =~ ^[0-9a-f]{64}$ && $(<src/$LLMPOD_RUNTIME_MARKER) == "$id" ]] ||
        fail '运行环境与源码不匹配，取消替换。'
    for item in "${programs[@]}"; do
        [[ -O $item && -d $item && ! -L $item ]] || fail "安装目录属主或类型异常 $item"
    done
    # Only the distribution's program entries may be replaced.
    shopt -s dotglob nullglob
    for item in src/* runtime/* "${entry%/*}"/*; do
        case "$item" in
            src/.lock|src/VERSION|src/RUNTIME|src/RUNTIME.arm64|src/llmpod|src/llmpod-*.dist-info|\
            runtime/ID|runtime/BUILD|runtime/NOTICES|runtime/python|runtime/tools|\
            "$entry"|"${entry%/*}/launcher.py"|"${entry%/*}/native_cli.py"|"${entry%/*}/native_state.py") ;;
            runtime/bin) [[ $entry == runtime/bin/* ]] || fail "存在非程序文件 $item" ;;
            *) fail "存在非程序文件 $item，取消替换。" ;;
        esac
    done
    shopt -u dotglob nullglob
}
save_install_config() {
    local config=$1
    if [[ -n ${LLMPOD_NODE_RELEASE_CA:-} ]]; then
        sed -i '/^LLMPOD_NODE_RELEASE_CA=/d' "$config"
        printf '\nLLMPOD_NODE_RELEASE_CA=%s\n' "$LLMPOD_NODE_RELEASE_CA" >> "$config"
    fi
    mv -T "$config" .env
}
write_config() {
    local config
    if [[ -s data/node_id ]]; then
        # Keep credentials and tuning intact when upgrading an old installation.
        local var LLMPOD_UDOCKER_MODEL_ROOT
        local missing=()
        for var in LLMPOD_UDOCKER_MODEL_ROOT LLMPOD_MODEL_STORE_DIR LLMPOD_UDOCKER_REPO_DIR; do
            if ! grep -q "^$var=." .env; then missing+=("$var"); fi
        done
        if (( !${#missing[@]} )) && [[ -z ${LLMPOD_NODE_RELEASE_CA:-} ]] &&
            grep -Fxq "LLMPOD_NODE_ADVERTISE_IP=$LLMPOD_INSTALL_IP" .env; then return 0; fi
        IFS= read -r LLMPOD_UDOCKER_MODEL_ROOT <<'LLMPOD_MODEL_ROOT'
{{model_dir}}
LLMPOD_MODEL_ROOT
        config=$(mktemp data/.node-env.XXXXXXXX)
        sed -E '/^(LLMPOD_UDOCKER_MODEL_ROOT|LLMPOD_MODEL_STORE_DIR|LLMPOD_UDOCKER_REPO_DIR)=$/d' .env > "$config"
        for var in "${missing[@]}"; do
            printf '\n%s=%s\n' "$var" "${!var}" >> "$config"
        done
        sed -i '/^LLMPOD_NODE_ADVERTISE_IP=/d' "$config"
        printf '\nLLMPOD_NODE_ADVERTISE_IP=%s\n' "$LLMPOD_INSTALL_IP" >> "$config"
        save_install_config "$config"
        return
    fi
    config=$(mktemp data/.node-env.XXXXXXXX)
    cat > "$config" <<'LLMPOD_CONFIG'
LLMPOD_NODE_MANAGER_URL={{manager_ws_url}}
LLMPOD_NODE_NETWORK_MODE={{network_mode}}
LLMPOD_NODE_CLUSTER_ID={{cluster_id}}
LLMPOD_NODE_TOKEN={{node_token}}
LLMPOD_NODE_BOOTSTRAP_TOKEN={{bootstrap_token}}
LLMPOD_NODE_RELEASE_URL={{release_url}}
LLMPOD_UDOCKER_MODEL_ROOT={{model_dir}}
LLMPOD_CONFIG
    if [[ $LLMPOD_INSTALL_MODE != '{{network_mode}}' ]]; then
        [[ -n '{{alternate_token}}' ]] || fail '此命令的接入模式已固定'
        sed -i '/^LLMPOD_NODE_\(NETWORK_MODE\|BOOTSTRAP_TOKEN\)=/d' "$config"
        printf 'LLMPOD_NODE_NETWORK_MODE=%s\nLLMPOD_NODE_BOOTSTRAP_TOKEN=%s\n' "$LLMPOD_INSTALL_MODE" '{{alternate_token}}' >> "$config"
    fi
    printf 'LLMPOD_NODE_NAME=%s\nLLMPOD_NODE_ADVERTISE_IP=%s\nLLMPOD_NODE_CPU_ONLY=%s\n' \
        "$LLMPOD_INSTALL_NAME" "$LLMPOD_INSTALL_IP" "$LLMPOD_INSTALL_CPU" >> "$config"
    if [[ -f .env ]]; then
        sed -E '/^(LLMPOD_NODE_(MANAGER_URL|NETWORK_MODE|CLUSTER_ID|TOKEN|BOOTSTRAP_TOKEN|ADVERTISE_IP|RELEASE_URL|ID|CPU_ONLY|NAME)|LLMPOD_UDOCKER_MODEL_ROOT|LLMPOD_UDOCKER_REPO_DIR|LLMPOD_MODEL_STORE_DIR)=/d' .env >> "$config"
    fi
    printf 'LLMPOD_MODEL_STORE_DIR=%s\nLLMPOD_UDOCKER_REPO_DIR=%s\n' "$model_store_dir" "$repo" >> "$config"
    save_install_config "$config"
    if [[ -f data/decommissioned ]]; then unlink data/decommissioned; fi
}
if [[ -x $entry && $refresh != 1 && -s data/node_id ]]; then
    check_install
    check_filesystems
    write_config
    echo "复用已有安装，启动节点并连接管理端"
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
mkdir -m700 -p tmp/install/{new,old} logs
trap 'restore_install' EXIT
# 先标记未完成的安装，路径检查失败后可以在不覆盖其他文件的前提下重选目录。
check_filesystems
# curl's meter uses CR-delimited rows. Never treat a chunked transfer's
# rolling "Total" (often 100% from the first byte) as a known file size.
download_progress() {
    local row percent filled bar='####################'
    local -a fields
    while IFS= read -r -d $'\r' row || [[ -n $row ]]; do
        [[ -n $row ]] || continue
        row=${row%$'\n'}
        if [[ $row == *'% Total'*$'\n'*Dload*Speed && $row != *curl:* ]]; then continue; fi
        read -ra fields <<< "$row"
        if [[ $row == *$'\n'* || ${#fields[@]} != 12 || ! ${fields[2]} =~ ^[0-9]{1,3}$ ]]; then
            printf '\n%s\n' "$row"
            continue
        fi
        percent=$((10#${fields[2]}))
        if (( percent > 0 && percent <= 100 )); then
            filled=$((percent / 5))
            printf '\r  [%-20s] %3d%%  %sB / %sB  %sB/s       ' \
                "${bar:0:filled}" "$percent" "${fields[3]}" "${fields[1]}" "${fields[11]}"
        else
            printf '\r  已下载 %sB  %sB/s  已用时 %s                ' "${fields[3]}" "${fields[11]}" "${fields[9]}"
        fi
    done
    printf '\n'
}
fetch() {
    local rc=0
    local args=(--proto '=https' --fail --show-error --retry 2 --connect-timeout 15)
    if [[ -n ${LLMPOD_NODE_RELEASE_CA:-} ]]; then args+=(--cacert "$LLMPOD_NODE_RELEASE_CA"); fi
    if [[ -t 1 && -t 2 && $1 != *.sha256 ]]; then
        curl "${args[@]}" "$base/$1" -o "tmp/install/$1" 2>&1 | download_progress >&2 || rc=$?
    else
        curl --silent "${args[@]}" "$base/$1" -o "tmp/install/$1" || rc=$?
    fi
    if (( rc )); then
        echo "下载失败（curl $rc）$base/$1，请检查网络后重新执行添加节点命令。" >&2
        return "$rc"
    fi
}
unpack() {
    local file=$1 digest=$2
    (cd tmp/install && printf '%s  %s\n' "$digest" "$file" | sha256sum -c -)
    tar --no-same-owner -xzf "tmp/install/$file" -C tmp/install/new
}
code="llmpod-node-$version-src.tar.gz"
step 2 "下载节点源码 $version"
echo "  获取源码校验文件 $base/$code.sha256"
fetch "$code.sha256"
read -r sha _ < "tmp/install/$code.sha256"
[[ $sha =~ ^[0-9a-f]{64}$ ]] || fail '无效的 SHA-256'
echo "  下载源码包 $code"
if [[ $base == https://llmpod.ai/src/download/node ]]; then
    bash -s -- "$code" "$sha" "tmp/install/$code" <<'LLMPOD_SOURCE_DOWNLOAD'
{{source_downloader}}
LLMPOD_SOURCE_DOWNLOAD
else
    fetch "$code"
fi
unpack "$code" "$sha"
[[ $(<tmp/install/new/src/VERSION) == "$version" ]] || fail '源码版本不一致'
[[ -f tmp/install/new/src/$LLMPOD_RUNTIME_MARKER ]] || fail "此版本缺少 Linux $LLMPOD_RUNTIME_ARCH 运行环境"
runtime_id=$(<tmp/install/new/src/$LLMPOD_RUNTIME_MARKER)
[[ $runtime_id =~ ^[0-9a-f]{64}$ ]] || fail '无效的运行环境版本'
runtime_file="llmpod-runtime-$runtime_id-linux-$LLMPOD_RUNTIME_ARCH.tar.gz"
step 3 "下载 Linux $LLMPOD_RUNTIME_ARCH 运行环境"
downloader=tmp/install/new/src/llmpod/apps/node/native/runtime_download.sh
# 管理端和安装包可独立更新，旧源码包仍把下载器放在 node 目录。
if [[ ! -f $downloader ]]; then downloader=tmp/install/new/src/llmpod/apps/node/runtime_download.sh; fi
if [[ $base == https://llmpod.ai/src/download/node && -f $downloader ]]; then
    source "$downloader"
    download_runtime "$runtime_file" "$runtime_id" "tmp/install/$runtime_file"
else
    # Private releases and older source packages keep their original URL.
    fetch "$runtime_file"
fi
step 4 "校验并解压运行环境，检查 Python 和 udocker"
unpack "$runtime_file" "$runtime_id"
printf '%s\n' "$runtime_id" > tmp/install/new/runtime/ID
(
    cd tmp/install/new
    bash -n bin/llmpod-node
    [[ -x bin/llmpod-node && -f bin/launcher.py && -f bin/native_cli.py && -f bin/native_state.py ]] || fail '缺少管理程序'
    runtime/python/bin/python3 -I -B -c 'import sys, llmpod, udocker
from llmpod.apps.node.app import main
if llmpod.__version__ != sys.argv[1]: raise SystemExit("源码版本不匹配")' "$version"
)
if [[ $1 == dedicated ]]; then mv -T tmp/install/new/bin tmp/install/new/runtime/bin; fi
if [[ $refresh == 1 ]]; then
    tmp/install/new/runtime/python/bin/python3 -I -B - <<'PY'
from pathlib import Path
from llmpod.apps.node.deployers.udocker import has_running_workloads
import os
if has_running_workloads(Path(os.environ["LLMPOD_UDOCKER_REPO_DIR"])):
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
step 5 "启动节点并连接管理端"
start_node
LLMPOD_INSTALL
    then break
    else rc=$?; fi
    if (( rc == 84 && interactive && !recovering )); then
        previous_store=$store previous_model=$model
        echo '请修改目录后重新确认。' >&2
        continue
    fi
    exit "$rc"
done
if (( interactive )); then exec 3>&-; fi

install_command() {
    local target="$LLMPOD_HOME/bin/llmpod-node" dir link existing parent mode
    # 老版本按 $0 定位运行环境，不能通过软链接启动。
    grep -Fq 'realpath -e -- "$0"' "$target" || return 1
    if (( EUID == 0 )); then
        dir=/usr/local/bin
        # 不把其他用户能替换的目录发布到系统 PATH。
        parent=${LLMPOD_HOME%/*}
        while [[ $parent ]]; do
            [[ -O $parent ]] || return 1
            mode=$(stat -c %a -- "$parent") || return 1
            (( (8#$mode & 0022) == 0 )) || return 1
            parent=${parent%/*}
        done
    else
        [[ ${HOME:-} == /* && $HOME != / && -w $HOME ]] || return 1
        dir="$HOME/.local/bin"
        if [[ :$PATH: != *":$dir:"* && :$PATH: == *":$HOME/bin:"* ]]; then dir="$HOME/bin"; fi
    fi
    link=$dir/llmpod-node
    existing=$(type -P llmpod-node || :)
    if [[ $existing && ! $existing -ef $target ]]; then
        printf '已存在其他命令 %q，保留原命令。\n' "$existing"
        return 1
    fi
    if [[ ! $link -ef $target ]]; then
        if [[ -e $link || -L $link ]]; then
            printf '保留已有文件 %q。\n' "$link"
            return 1
        fi
        (umask 022; mkdir -p -- "$dir") || return 1
        ln -sT -- "$target" "$link" || return 1
    fi
    if [[ :$PATH: != *":$dir:"* && ! $existing ]]; then
        printf '命令已安装到 %q，当前终端请执行 export PATH=%q:"$PATH"\n' "$link" "$dir"
    fi
    echo '查看节点状态  llmpod-node status'
}
install_command || printf '请使用 %q status 查看节点状态。\n' "$LLMPOD_HOME/bin/llmpod-node"
