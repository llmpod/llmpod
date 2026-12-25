#!/usr/bin/env bash
# Embedded by the Manager during bootstrap. Upgrades run this installed copy.
# Only the origin supplies the checksum, even when a mirror wins the race.
set -euo pipefail
file=$1 digest=$2 dest=$3
labels=(CNB GitHub 官网)
urls=(
    https://cnb.cool/btpanel/llmpod/-/releases/download/node-source
    https://github.com/llmpod/llmpod/releases/download/node-source
    https://llmpod.ai/src/download/node
)
args=(-q --proto '=https' --proto-redir '=https' --location --max-redirs 5 --fail --silent
      --connect-timeout 15 --speed-time 60 --speed-limit 512 --max-filesize 67108864
      --header 'Cache-Control: no-cache')
if [[ -n ${LLMPOD_NODE_RELEASE_CA:-} ]]; then args+=(--cacert "$LLMPOD_NODE_RELEASE_CA"); fi

tmp=$(mktemp -d "$dest.tmp.XXXXXX")
pids=()
cleanup() {
    for pid in "${pids[@]}"; do kill "$pid" 2>/dev/null || :; done
    wait || :
    rm -f -- "$tmp"/[0-9]
    rmdir -- "$tmp"
}
trap cleanup EXIT
trap 'exit 130' INT TERM HUP
echo '  正在并行下载源码包（CNB、GitHub、官网）' >&2
attempts=()
start_fetch() {
    local i=$1
    shift
    attempts[i]=$((${attempts[i]:-0} + 1))
    # Limit chunked responses on older curl builds as well.
    (ulimit -f 65536; exec curl "${args[@]}" "$@" --output "$tmp/$i" "${urls[i]}/$file") &
    pids[i]=$!
}
for i in "${!urls[@]}"; do start_fetch "$i"; done

# Ubuntu 20.04 has Bash 5.0 without wait -n -p. Reap only completed jobs.
next_report=$((SECONDS + 5))
while (( ${#pids[@]} )); do
    for i in "${!pids[@]}"; do
        pid=${pids[i]}
        if kill -0 "$pid" 2>/dev/null; then continue; fi
        unset 'pids[i]'
        if wait "$pid"; then
            [[ -s "$tmp/$i" ]] || continue
            actual=$(sha256sum < "$tmp/$i")
            if [[ ${actual%% *} == "$digest" ]]; then
                mv -- "$tmp/$i" "$dest"
                echo "  已从 ${labels[i]} 下载并校验源码包" >&2
                exit 0
            fi
            echo "  ${labels[i]} 源码包 SHA-256 不匹配，已跳过" >&2
        else
            rc=$?
            if (( attempts[i] < 3 )) && [[ $rc =~ ^(6|7|18|28|33|35|36|52|55|56|92)$ ]]; then
                if [[ -s $tmp/$i && $rc =~ ^(18|28|56|92)$ ]]; then
                    echo "  ${labels[i]} 下载中断，尝试断点续传" >&2
                    start_fetch "$i" --continue-at -
                else
                    echo "  ${labels[i]} 下载失败（curl $rc），重新下载" >&2
                    rm -f -- "$tmp/$i"
                    start_fetch "$i"
                fi
            else
                echo "  ${labels[i]} 源码包下载失败（curl $rc）" >&2
            fi
        fi
    done
    if (( ${#pids[@]} && SECONDS >= next_report )); then
        # 各镜像的响应长度未必已知，展示各自实收字节，避免把重复下载相加。
        progress=''
        for i in "${!pids[@]}"; do
            size=$(stat -c %s "$tmp/$i" 2>/dev/null || echo 0)
            progress+="  ${labels[i]} $((size / 1024)) KiB"
        done
        printf '  源码包下载中，已用 %s 秒%s\n' "$SECONDS" "$progress" >&2
        next_report=$((SECONDS + 5))
    fi
    if (( ${#pids[@]} )); then sleep 0.1; fi
done
echo "无法下载匹配的源码包 $file，请稍后重试。" >&2
exit 1
