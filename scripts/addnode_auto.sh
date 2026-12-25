#!/bin/bash
set -euo pipefail
fail() { echo "$*" >&2; exit 1; }
[[ $(uname -s) == Linux ]] || fail '仅支持 Linux 节点。'
container_marker=${container:-}
in_container=0
if [[ -f /.dockerenv || -f /run/.containerenv || -n ${KUBERNETES_SERVICE_HOST:-} || -n $container_marker ]] ||
   grep -Eq '/(docker|kubepods|cri-containerd|lxc)([./:-]|$)' /proc/1/cgroup ||
   awk '$5 == "/" && /\/(docker|containerd|io.containerd.snapshotter.v1.overlayfs)\// { found=1 } END { exit !found }' /proc/1/mountinfo ||
   timeout 2 systemd-detect-virt --container --quiet 2>/dev/null; then
    in_container=1
fi
arch=$(uname -m)
home=${LLMPOD_HOME:-/opt/llmpod}
if (( EUID )) && [[ -z ${LLMPOD_HOME:-} && ! -e $home && ! -w /opt ]]; then home=${HOME:-}/llmpod; fi
docker_ok=0 native_ok=0 old_docker=0 old_native=0 remote=0
why='未安装 Docker'
if command -v docker >/dev/null; then
    endpoint=${DOCKER_HOST:-$(timeout 3 docker context inspect --format '{{.Endpoints.docker.Host}}' 2>/dev/null || true)}
    if [[ $endpoint && $endpoint != unix://* ]]; then
        why='检测到远程 Docker，无法确认挂载路径'
        remote=1
    elif result=$(timeout 5 docker info 2>&1); then
        why='本机 Docker 可用'
        docker_ok=1
        if timeout 3 docker inspect --type container '{{container_name}}' >/dev/null 2>&1; then old_docker=1; fi
    elif [[ $result == *'permission denied'* ]]; then why='无权访问 Docker'
    else why='Docker 服务未启动或响应超时'
    fi
elif (( !in_container && EUID == 0 )); then
    docker_ok=1
    why='未安装 Docker，后续需单独确认依赖安装'
fi
if [[ $arch == x86_64 || $arch == aarch64 || $arch == arm64 ]] && { (( EUID )) || command -v setpriv >/dev/null; }; then
    native_ok=1
    for bin in curl tar gzip sha256sum flock realpath df awk; do
        if ! command -v "$bin" >/dev/null; then echo "udocker 安装缺少 $bin"; native_ok=0; fi
    done
fi
if [[ ( -f $home/src/RUNTIME || -f $home/src/RUNTIME.arm64 ) && -f $home/.env ]]; then old_native=1; fi
echo "Linux $arch，UID $EUID，PID 1 为 $(cat /proc/1/comm)，$why。"
if (( in_container )); then
    echo '检测到容器环境。使用宿主 Docker 时，实例和挂载路径均位于宿主机。'
fi
(( native_ok )) || echo 'udocker 需要 x86_64 或 ARM64，root 安装还需 setpriv。'
(( docker_ok || native_ok )) || fail '没有可用的安装方式。'
recommended=''
if (( old_native || old_docker )); then
    echo "检测到已有安装，请核对目录 $home 和 Docker 容器。"
    if (( old_native && !old_docker && native_ok )); then recommended=2
    elif (( old_docker && !old_native && docker_ok )); then recommended=1; fi
elif (( !remote )); then
    if (( native_ok && (in_container || !docker_ok) )); then recommended=2
    elif (( docker_ok )); then recommended=1; fi
fi
label() {
    if (( !$2 )); then echo '（当前不可用）'
    elif [[ $recommended == "$1" ]]; then echo '（推荐）'; fi
}
interactive=0
if [[ -t 1 && -z ${LLMPOD_BOOTSTRAP_ASSUME_YES:-} ]] && { exec 3<>/dev/tty; } 2>/dev/null; then
    interactive=1
    export LLMPOD_AUTO_MENU=1
    unset LLMPOD_MENU_CPU_REASON
    docker_label="标准 Docker 环境安装$(label 1 "$docker_ok")"
    native_label="udocker 环境安装$(label 2 "$native_ok")"
{{addnode_ui}}
elif (( old_docker || remote )); then
    fail '请核对已有容器或远程 Docker，显式指定 deployer=docker 或 udocker。'
fi
while :; do
    choice=$recommended
    if (( interactive )); then ui_run auto <&3; fi
    rc=0
    if [[ $choice == 1 && $docker_ok == 1 ]]; then
        if bash -s <<'LLMPOD_DOCKER_INSTALLER'
{{docker_script}}
LLMPOD_DOCKER_INSTALLER
        then exit 0; else rc=$?; fi
    elif [[ $choice == 2 && $native_ok == 1 ]]; then
        ignored='{{ignored}}'
        if [[ $ignored ]]; then echo "已选择 udocker，Docker 的 $ignored 设置将被忽略。"; fi
        if bash -s <<'LLMPOD_NATIVE_INSTALLER'
{{native_script}}
LLMPOD_NATIVE_INSTALLER
        then exit 0; else rc=$?; fi
    else
        fail '请明确选择可用方式，或通过 API 指定 deployer=docker 或 udocker。'
    fi
    if (( !interactive || rc != 83 )); then exit "$rc"; fi
done
