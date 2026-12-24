#!/usr/bin/env bash
# Shared by the bootstrap installer and native upgrades. Only runtime archives
# are mirrored. The trusted digest comes from the verified Node source archive.
download_runtime() (
    set -euo pipefail
    export LC_ALL=C
    local file=$1 digest=$2 dest=$3
    local -a labels=(CNB GitHub 官网)
    local -a urls=(
        https://cnb.cool/btpanel/llmpod/-/releases/download/node-runtime
        https://github.com/llmpod/llmpod/releases/download/node-runtime
        https://llmpod.ai/src/download/node
    )
    local -a args=(-q --proto '=https' --proto-redir '=https' --location --max-redirs 5 --fail)
    if [[ -n ${LLMPOD_NODE_RELEASE_CA:-} ]]; then args+=(--cacert "$LLMPOD_NODE_RELEASE_CA"); fi

    probe() {
        local stats code speed
        # Bound the sample even on old curl versions when Range is ignored.
        stats=$(curl "${args[@]}" --silent --max-time 5 --range 0-2097151 \
            --output >(head -c 2097152 >/dev/null) --write-out '%{http_code} %{speed_download}' \
            "${urls[$1]}/$file" || :)
        read -r code speed <<< "$stats"
        if [[ $code == 200 || $code == 206 ]]; then
            printf '%s %s\n' "${speed%%.*}" "$1"
        fi
    }

    echo '  正在并行测速 CNB、GitHub 和官网（最多 5 秒）' >&2
    local tmp i speed rc actual attempt
    tmp=$(mktemp -d "$dest.tmp.XXXXXX")
    trap 'rm -f -- "$tmp"/[0-9] "$tmp/archive"; rmdir -- "$tmp"' EXIT
    for i in "${!urls[@]}"; do
        probe "$i" > "$tmp/$i" &
    done
    wait
    # Always keep the origin as a fallback, even if its probe timed out.
    if [[ ! -s $tmp/2 ]]; then echo '0 2' > "$tmp/2"; fi
    while read -r speed i; do
        printf '  从 %s 下载 %s（测速 %s B/s）\n' "${labels[i]}" "$file" "$speed" >&2
        local -a fetch_args=("${args[@]}" --connect-timeout 15 --speed-time 90 --speed-limit 1024
            --max-filesize 1073741824 --show-error --output "$tmp/archive" "${urls[i]}/$file")
        for attempt in 1 2; do
            rc=0
            if [[ -t 2 ]] && declare -F download_progress >/dev/null; then
                curl "${fetch_args[@]}" 2>&1 | download_progress >&2 || rc=$?
            else
                curl "${fetch_args[@]}" --silent || rc=$?
            fi
            if (( rc == 0 )); then
                actual=$(sha256sum < "$tmp/archive")
                if [[ ${actual%% *} == "$digest" ]]; then
                    mv -- "$tmp/archive" "$dest"
                    exit 0
                fi
                echo "  ${labels[i]} SHA-256 校验失败" >&2
                break
            fi
            if [[ $attempt == 1 && $rc =~ ^(18|28|56|92)$ && -s $tmp/archive ]]; then
                echo "  ${labels[i]} 下载中断，尝试断点续传" >&2
                fetch_args+=(--continue-at -)
            else
                break
            fi
        done
        rm -f -- "$tmp/archive"
        echo "  ${labels[i]} 下载失败，尝试其他可用源" >&2
    done < <(sort -nr "$tmp"/[0-9])
    echo "没有可用的运行环境下载源，请检查网络后重试。" >&2
    exit 1
)

if [[ ${BASH_SOURCE[0]} == "$0" ]]; then
    download_runtime "$@"
fi
