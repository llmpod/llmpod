#!/bin/bash
# Offline lifecycle check with the actual packages. Only the download source is
# replaced. Run from the repo root after scripts/udocker/build.sh DIST.
set -euo pipefail
dist=$(realpath "${1:?Specify the build output directory}")
version=${2:-$(awk -F'"' '/^__version__ = /{print $2;exit}' llmpod/__init__.py)}
test -r "$dist/llmpod-node-$version-src.tar.gz"
work=$(mktemp -d)
trap 'rm -r -- "$work"' EXIT
chmod 755 "$work"
install -m644 tests/e2e/udocker_decommission.py "$work/"
cat > "$work/curl" <<'SH'
#!/bin/bash
set -eu
(( EUID != 0 ))
if [[ -e /tmp/fail-fetch ]]; then exit 22; fi
while [[ $1 != -o ]]; do url=$1; shift; done
cp -- "/dist/${url##*/}" "$2"
SH
chmod 755 "$work/curl"
cat > "$work/probe.py" <<'PY'
"""Use the deployer's real independent process group with a CPU-only HTTP probe."""
import asyncio
import sys
from llmpod.apps.node.deployers.udocker import UDockerDeployer, _locked


async def main():
    deployer = UDockerDeployer(repo_dir="udocker")
    work = deployer.runtime_dir / "probe"
    work.mkdir(exist_ok=True)
    async with _locked(work / "lock") as lock:
        if sys.argv[1] == "stop":
            await deployer._stop(work, 5)
            # The probe used _launch directly, so it has no workload for remove().
            (work / "run.json").unlink()
            (work / "run.log").unlink()
        else:
            await deployer._launch(work, lock, [
                sys.executable, "-I", "-m", "http.server", "8765", "--bind", "127.0.0.1", "--directory", "models"
            ])


asyncio.run(main())
PY
chmod 644 "$work/probe.py"
sed -e '/^{{root_launcher}}$/ {
r scripts/udocker/root-launcher
d
}' -e '/^{{addnode_ui}}$/ {
r scripts/addnode_ui.sh
d
}' -e "s/{{node_version}}/$version/g" -e 's|{{release_url}}|https://test.invalid|g' \
    -e 's|{{manager_ws_url}}|ws://127.0.0.1:1/ws/node|g' -e 's/{{cluster_id}}/1/g' -e 's/{{network_mode}}/tunnel/g' \
    -e 's|{{model_dir}}|/data/models|g' -e 's/{{node_ip}}/192.0.2.8/g' -e 's/{{node_token}}/test-only/g' -e 's/{{bootstrap_token}}/test-only/g' \
    scripts/udocker/addnode.sh > "$work/install"
chmod 644 "$work/install"
for account in ${TEST_ACCOUNTS:-0:0 1000:1000 12345:23456}; do
    opts=()
    if [[ $account != 0:0 ]]; then opts+=(--cap-drop ALL); fi
    if [[ $account == 12345:* ]]; then opts+=(--tmpfs /opt/llmpod:exec,uid=12345,gid=23456); fi
    opts+=(--tmpfs /tmp/protected:exec,mode=1777 -v "$work:/tmp/protected/src/volume:ro")
    docker run --rm --network none --user "$account" "${opts[@]}" --security-opt no-new-privileges \
        -v "$work:/fixture:ro" -v "$dist:/dist:ro" -i "ubuntu:${UBUNTU_VERSION:-24.04}" bash -seu <<'SH'
set -o pipefail
trap 'echo "Failure on line $LINENO" >&2' ERR
export PATH=/fixture:$PATH
if (( EUID == 1000 )) && ! id -un >/dev/null 2>&1; then
    export HOME=/tmp/home
    mkdir -p "$HOME"
fi
if (( EUID == 1000 )); then export PATH="$HOME/.local/bin:$PATH"; fi
if LLMPOD_HOME=/tmp/protected LLMPOD_REFRESH_RUNTIME=1 bash < /fixture/install > /tmp/error 2>&1; then exit 1; fi
grep -q '挂载点' /tmp/error
if (( EUID != 0 )); then
    mkdir -p /tmp/project/{src,bin,runtime}
    echo important > /tmp/project/src/user-code
    if LLMPOD_HOME=/tmp/project LLMPOD_REFRESH_RUNTIME=1 bash < /fixture/install > /tmp/error 2>&1; then exit 1; fi
    grep -q '已有 LLMPod 安装' /tmp/error
    grep -q important /tmp/project/src/user-code
fi
mkdir -p /tmp/unrelated/{data,tmp/install/new,tmp/install/old,src}
touch /tmp/unrelated/{data/launcher.lock,tmp/install/.llmpod}
echo important > /tmp/unrelated/src/user-file
if LLMPOD_HOME=/tmp/unrelated bash < /fixture/install > /tmp/error 2>&1; then exit 1; fi
grep -q '目录冲突' /tmp/error
grep -q important /tmp/unrelated/src/user-file
touch /tmp/fail-fetch
for attempt in 1 2; do
    result=0
    bash < /fixture/install > /tmp/install.log 2>&1 || result=$?
    [[ $result == 22 ]] || { cat /tmp/install.log; exit 1; }
    grep -Fq '[2/5] 下载节点源码' /tmp/install.log
    grep -Fq '下载失败（curl 22）' /tmp/install.log
    if grep -Fq '[3/5]' /tmp/install.log; then exit 1; fi
done
rm /tmp/fail-fetch
if (( EUID == 0 )); then test ! -L /usr/local/bin/llmpod-node; fi
bash < /fixture/install > /tmp/install.log
for step in {1..5}; do grep -Fq "[$step/5]" /tmp/install.log; done
if grep -Eq $'\r|test-only' /tmp/install.log; then exit 1; fi
dir=/opt/llmpod
case $EUID in
    0) user=llmpod; uid=$(id -u llmpod); test "$uid" != 0; test -O "$dir/bin/llmpod-node" ;;
    1000) user=$(id -un 2>/dev/null || true); [[ $user != 1000 ]] || user=uid1000; uid=$EUID; dir=$HOME/llmpod ;;
    *) user=uid$EUID; uid=$EUID ;;
esac
test "$(stat -c %u:%a "$dir/.env")" = "$uid:600"
test "$(stat -c %u "$dir/udocker/lib/VERSION")" = "$uid"
test -x "$dir/bin/llmpod-node"
if (( EUID == 0 || EUID == 1000 )); then
    shortcut=/usr/local/bin/llmpod-node
    if (( EUID == 1000 )); then shortcut="$HOME/.local/bin/llmpod-node"; fi
    test "$(command -v llmpod-node)" = "$shortcut"
    test "$(readlink "$shortcut")" = "$dir/bin/llmpod-node"
    (cd / && llmpod-node version && llmpod-node status)
fi
if "$dir/bin/llmpod-node" start > /tmp/duplicate.log 2>&1; then exit 1; fi
grep -q 'already running' /tmp/duplicate.log
pid=$(sed -nE 's/.*PID ([0-9]+).*/\1/p' /tmp/install.log)
test "$(awk '/^Uid:/{print $3}' /proc/"$pid"/status)" = "$uid"
if (( EUID == 0 )); then
    setpriv --reuid="$uid" --regid="$(id -g llmpod)" --clear-groups cat /proc/"$pid"/environ > /tmp/node-env
else
    cat /proc/"$pid"/environ > /tmp/node-env
fi
tr '\0' '\n' < /tmp/node-env | grep -Fx "USER=$user"
echo "installer=$EUID node=$uid directory=$dir"
cd "$dir"
export PATH="$dir/bin:$PATH"
worker=()
if (( EUID == 0 )); then worker=(setpriv --reuid="$uid" --regid="$(id -g llmpod)" --clear-groups); fi
probe() { "${worker[@]}" runtime/python/bin/python3 -I -B /fixture/probe.py "$1"; }
alive() { "${worker[@]}" runtime/tools/bin/curl --retry 4 --retry-connrefused --max-time 2 -fsS http://127.0.0.1:8765/test | grep -Fx model; }
expect_error() { local code=$1; shift; local result=0; "$@" > /tmp/error 2>&1 || result=$?; test "$result" = "$code" || { cat /tmp/error; return 1; }; }
llmpod-node --help | grep -q 'doctor'
llmpod-node version | grep -F "LLMPod Node $(cat src/VERSION)"
llmpod-node status | grep -F "PID $pid，"
llmpod-node doctor > /tmp/doctor || { cat /tmp/doctor; exit 1; }
if grep -q test-only /tmp/doctor; then exit 1; fi
expect_error 2 llmpod-node logs -n -1
expect_error 2 llmpod-node trial 3
expect_error 1 llmpod-node uninstall --yes
echo model > models/test
echo node-cli-test > data/node_id
sha256sum .env data/node_id models/test udocker/lib/VERSION > /tmp/keep
probe start
alive
llmpod-node logs -n 100 | grep -F 'Starting LLMPod Node'
worker_pid() { runtime/python/bin/python3 -I -c 'import json;print(json.load(open("data/guardian.json"))["pid"])'; }
old=$(worker_pid)
kill -KILL "$old"
for _ in {1..80}; do
    new=$(worker_pid)
    if [[ $new != None && $new != "$old" ]]; then break; fi
    sleep .1
done
test "$new" != None && test "$old" != "$new"
llmpod-node status | grep -F '重启次数 1'
kill -KILL "$pid"
for _ in {1..50}; do
    if llmpod-node status >/dev/null 2>&1; then continue; elif [[ $? == 3 ]]; then break; fi
    sleep .1
done
expect_error 3 llmpod-node status
llmpod-node start
alive
llmpod-node restart
llmpod-node status > /tmp/status
if grep -q "PID $pid，" /tmp/status; then exit 1; fi
alive
llmpod-node stop
llmpod-node stop
expect_error 3 llmpod-node status
expect_error 1 llmpod-node uninstall --yes
grep -q '托管推理' /tmp/error
alive
probe stop
LLMPOD_UDOCKER_EXEC_MODE=invalid llmpod-node start
# The guardian logs exit 78 before releasing the launcher lock.
flock -w 10 data/launcher.lock true
grep -q '退出码 78' logs/node.log
grep -q 'LLMPOD_UDOCKER_EXEC_MODE' logs/node.log
expect_error 3 llmpod-node status
refresh() { LLMPOD_HOME="$dir" LLMPOD_REFRESH_RUNTIME=1 bash < /fixture/install; }
LLMPOD_MODEL_STORE_DIR="$dir/src/models" expect_error 1 refresh
grep -q '数据目录' /tmp/error
touch src/user-file
expect_error 1 refresh
grep -q '非程序文件' /tmp/error
unlink src/user-file
cp runtime/ID /tmp/runtime-id
echo invalid > runtime/ID
expect_error 1 refresh
grep -q '运行环境与源码不匹配' /tmp/error
cat /tmp/runtime-id > runtime/ID
refresh > /tmp/refresh.log
llmpod-node stop
sha256sum -c /tmp/keep
LLMPOD_MODEL_STORE_DIR="$dir/src/models" expect_error 1 llmpod-node uninstall --yes
grep -Fq "数据目录 $dir/src/models" /tmp/error
mv udocker/lib/VERSION udocker/lib/VERSION.saved
expect_error 1 llmpod-node doctor
grep -q '失败.*udocker 引擎' /tmp/error
test ! -e udocker/lib/VERSION
mv udocker/lib/VERSION.saved udocker/lib/VERSION
expect_error 1 llmpod-node uninstall < /dev/null
grep -q -- '--yes' /tmp/error
llmpod-node uninstall --yes
test ! -e src && test ! -e runtime
if (( EUID == 1000 )); then test ! -L "$shortcut"; fi
sha256sum -c /tmp/keep
cd /
bash < /fixture/install > /tmp/reinstall.log
if (( EUID == 1000 )); then test -L "$shortcut"; fi
cd "$dir"
llmpod-node status
sha256sum -c /tmp/keep
llmpod-node stop
llmpod-node > /tmp/foreground.log 2>&1 &
foreground=$!
for _ in {1..50}; do
    if llmpod-node status 2>/dev/null | grep -q "前台运行中，PID $foreground，"; then break; fi
    sleep 0.1
done
llmpod-node status | grep -F "前台运行中，PID $foreground，"
expect_error 1 llmpod-node restart
llmpod-node stop
wait "$foreground" || test "$?" = 143
expect_error 3 llmpod-node status
decommission() {
    PATH="$PWD/runtime/tools/bin:$PWD/bin:$PATH" LLMPOD_DEPLOYER_TYPE=udocker LLMPOD_MODEL_STORE_DIR="$PWD/models" \
        "${worker[@]}" runtime/python/bin/python3 -I -B /fixture/udocker_decommission.py "$@" ||
        { if [[ -f logs/node.log ]]; then tail -60 logs/node.log; fi; exit 1; }
}
if (( EUID == 1000 || EUID == 0 )); then decommission; fi
if (( EUID == 1000 )); then
    # 旧版在线注销只清身份。即使 VERSION 与本次发布相同，也应替换残留的旧源码。
    mv data/node_id data/decommissioned
    touch src/llmpod/old-source
    LLMPOD_HOME="$dir" bash < /fixture/install > /tmp/fresh.log
    grep -Fq '[2/5] 下载节点源码' /tmp/fresh.log
    test ! -e src/llmpod/old-source && test ! -e data/decommissioned
    grep -Fx model models/test
    llmpod-node stop
    # Use a fresh installation with no retained model or shared layer.
    cd /
    export HOME=/tmp/fresh-user
    mkdir -p "$HOME"
    export LLMPOD_HOME="$HOME/llmpod" PATH="$HOME/.local/bin:/fixture:/usr/bin:/bin"
    bash < /fixture/install > /tmp/fresh-node.log
    test -L "$HOME/.local/bin/llmpod-node"
    cd "$LLMPOD_HOME"
    bin/llmpod-node stop
    decommission --fresh
    cd /
    test ! -e "$LLMPOD_HOME"
fi
if (( EUID == 0 )); then
    cd /
    export LLMPOD_HOME=/tmp/persist/app/node
    export LLMPOD_UDOCKER_REPO_DIR=/tmp/persist/cache/images LLMPOD_MODEL_STORE_DIR=/tmp/persist/weights/models
    bash < /fixture/install
    cd "$LLMPOD_HOME"
    bin/llmpod-node stop
    echo registered > data/node_id
    sed -i -e '/^LLMPOD_UDOCKER_.*DIR=/d' -e '/^LLMPOD_MODEL_STORE_DIR=/d' -e '/^LLMPOD_UDOCKER_MODEL_ROOT=/d' \
        -e 's/BOOTSTRAP_TOKEN=test-only/BOOTSTRAP_TOKEN=keep-me/' .env
    chown llmpod:llmpod .env data/node_id
    bash < /fixture/install
    bin/llmpod-node stop
    grep -Fx LLMPOD_NODE_BOOTSTRAP_TOKEN=keep-me .env
    grep -Fx LLMPOD_UDOCKER_MODEL_ROOT=/data/models .env
    grep -Fx LLMPOD_UDOCKER_REPO_DIR="$LLMPOD_UDOCKER_REPO_DIR" .env
    grep -Fx LLMPOD_MODEL_STORE_DIR="$LLMPOD_MODEL_STORE_DIR" .env
    unset LLMPOD_MODEL_STORE_DIR LLMPOD_UDOCKER_REPO_DIR
    bin/llmpod-node start
    bin/llmpod-node stop
    test ! -e udocker && test ! -e models
fi
echo "CLI lifecycle OK ($EUID)"
SH
done
