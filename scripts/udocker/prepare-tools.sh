#!/usr/bin/env bash
# Assemble runtime tools on an Ubuntu 24.04 build machine with distribution
# packages curl, file, ca-certificates and their normal dependencies installed.
# Usage: [ENG_LIB=/path/to/udocker-englib-1.2.11.tar.gz] ./prepare-tools.sh OUT [amd64|arm64]
set -euo pipefail
export LC_ALL=C
umask 022
if [[ $# -lt 1 || $# -gt 2 ]]; then echo 'Usage: prepare-tools.sh OUT [amd64|arm64]' >&2; exit 2; fi
. /etc/os-release
host=$(dpkg --print-architecture)
if [[ $ID != ubuntu || $VERSION_ID != 24.04 || ( $host != amd64 && $host != arm64 ) ]]; then
  echo 'Build on Ubuntu 24.04 amd64 or arm64' >&2
  exit 1
fi
target=${2:-$host}
case "$target" in
  amd64) cpu=x86_64 ;;
  arm64) cpu=aarch64 ;;
  *) echo "Unsupported architecture: $target" >&2; exit 2 ;;
esac
mkdir -p -- "$1"
out=$(cd -- "$1" && pwd)
tools="$out/tools"
notices="$out/NOTICES"
if [[ -e $tools || -e $notices ]]; then echo 'Output already exists, use an empty directory' >&2; exit 1; fi
mkdir -p "$tools"/{lib,bin} "$notices"/{ubuntu,common-licenses,englib}

name=udocker-englib-1.2.11.tar.gz
sha256=2a4804ba82e087ca3e99305fce9887227925d2b56aaefcad6474c4cb86b7a157
primary="https://download.a.incd.pt/udocker/$name"
mirror="https://raw.githubusercontent.com/jorge-lip/udocker-builds/master/tarballs/$name"
valid_englib() {
  [[ -f $1 ]] && [[ $(sha256sum < "$1" | cut -d' ' -f1) == "$sha256" ]]
}
if [[ -n ${ENG_LIB:-} ]]; then
  cp -L -- "$ENG_LIB" "$tools/$name"
else
  # Both architectures ship the same archive. Publish only verified downloads
  # and keep them across builds even if a subsequent step fails.
  cache=${XDG_CACHE_HOME:-$HOME/.cache}/llmpod/englib
  mkdir -p -- "$cache"
  if valid_englib "$cache/$name"; then
    echo "Using cached $name"
  else
    partial=$(mktemp "$cache/$name.XXXXXXXX")
    trap 'rm -- "$partial"' EXIT
    for url in "$primary" "$mirror"; do
      if /usr/bin/curl --proto '=https' -fsSL --connect-timeout 15 --max-time 300 \
          --retry 2 --retry-all-errors -o "$partial" "$url" && valid_englib "$partial"; then
        mv -T -- "$partial" "$cache/$name"
        trap - EXIT
        break
      fi
      echo "Failed to download or verify $url" >&2
    done
    valid_englib "$cache/$name" || exit 1
  fi
  cp -- "$cache/$name" "$tools/$name"
fi
chmod 644 "$tools/$name"
(cd "$tools" && echo "$sha256  $name" | sha256sum -c -)
[[ "$(tar -xOf "$tools/$name" udocker_dir/lib/VERSION)" == 1.2.11 ]]
tar --no-same-owner --no-same-permissions -xzf "$tools/$name" -C "$notices/englib" --strip-components=2 udocker_dir/doc
# 节点的 PATH 把这两个入口排在最前。用系统路径探测，避免再次调用自己。
# 只在回退到内置 musl 工具时隔离宿主 glibc 的预加载库。
cat > "$tools/bin/curl" <<'EOF'
#!/bin/sh
lib="$(CDPATH= cd -- "$(dirname -- "$0")/../lib" && pwd)" || exit 1
export CURL_CA_BUNDLE="${CURL_CA_BUNDLE:-$lib/ca-certificates.crt}"
for tool in /usr/bin/curl /usr/local/bin/curl /bin/curl; do
    [ -x "$tool" ] && [ ! "$tool" -ef "$0" ] || continue
    info=$("$tool" -q --proto '=https' --proto-redir '=https' --max-filesize 67108864 --version 2>/dev/null) || continue
    if printf '%s\n' "$info" | grep -Eq '^Protocols:.*[[:space:]]https([[:space:]]|$)'; then
        exec "$tool" "$@"
    fi
done
unset LD_PRELOAD
exec "$lib/ld-musl.so.1" --library-path "$lib" "$lib/curl.bin" "$@"
EOF
cat > "$tools/bin/file" <<'EOF'
#!/bin/sh
for tool in /usr/bin/file /usr/local/bin/file /bin/file; do
    [ -x "$tool" ] && [ ! "$tool" -ef "$0" ] || continue
    kind=$("$tool" -Lb /bin/sh 2>/dev/null) || continue
    case "$kind" in
        ELF*) exec "$tool" "$@" ;;
    esac
done
unset LD_PRELOAD
lib="$(CDPATH= cd -- "$(dirname -- "$0")/../lib" && pwd)" || exit 1
export MAGIC="$lib/magic.mgc"
exec "$lib/ld-musl.so.1" --library-path "$lib" "$lib/file.bin" "$@"
EOF
chmod 755 "$tools"/bin/{curl,file}
# Use a private musl loader so neither command links to the container's glibc.
# This is a separate docker run, so BuildKit's proxy build args do not apply.
# Pass only variable names in argv. apk also expects lowercase proxy names.
proxy_args=()
for var in http_proxy https_proxy no_proxy; do
    upper=${var^^}
    if [[ -z ${!var:-} && -n ${!upper:-} ]]; then export "$var=${!upper}"; fi
    if [[ -n ${!var:-} ]]; then proxy_args+=(--env "$var"); fi
done
# Run apk on the build host CPU. Resolve the target's signed packages into
# an empty filesystem without executing any target binaries or install scripts.
docker run --rm --platform "linux/$host" --network "${LLMPOD_BUILD_NETWORK:-bridge}" "${proxy_args[@]}" -v "$out:/out" \
    alpine@sha256:5291449c3df73caf6ed85e649dec1b9e818b39a5d8c871e97afc13e9cd5e8fa8 sh -ec '
    mkdir -p /target/etc/apk/keys
    cp /usr/share/apk/keys/"$1"/* /target/etc/apk/keys/
    grep /main /etc/apk/repositories > /target/etc/apk/repositories
    for attempt in 1 2 3; do
        apk --root /target --arch "$1" --initdb --no-scripts --no-cache add curl=8.14.1-r4 file=5.46-r2 && break
        [ "$attempt" -lt 3 ] || { echo "Alpine $1 package installation failed after 3 attempts" >&2; exit 1; }
        echo "Retrying Alpine $1 package installation (attempt $((attempt + 1))/3)" >&2
        sleep "$((attempt * 3))"
    done
    : > /target/etc/apk/repositories
    apk --root /target info -v | sort > /out/NOTICES/alpine-packages.txt
    apk --root /target info --license > /out/NOTICES/alpine-licenses.txt
    cd /out/tools/lib
    cp /target/lib/ld-musl-"$1".so.1 ld-musl.so.1
    cp /target/usr/bin/curl curl.bin
    cp /target/usr/bin/file file.bin
    cp /target/usr/share/misc/magic.mgc .
    cp -a /target/usr/lib/*.so.* .
' sh "$cpu"
cat /usr/share/ca-certificates/mozilla/*.crt > "$tools/lib/ca-certificates.crt"
cp /usr/share/doc/ca-certificates/copyright "$notices/ubuntu/ca-certificates.copyright"
if [[ $target == "$host" ]]; then
    # 构建机已安装系统工具，直接验证随包二进制，避免漏掉缺失的依赖。
    loader=(env -u LD_PRELOAD "$tools/lib/ld-musl.so.1" --library-path "$tools/lib")
    "${loader[@]}" "$tools/lib/curl.bin" --version
    MAGIC="$tools/lib/magic.mgc" "${loader[@]}" "$tools/lib/file.bin" "$tools/lib/curl.bin" | grep ELF
fi
(cd "$tools" && sha256sum bin/* lib/* *.tar.gz) > "$notices/SHA256SUMS"
cat > "$notices/README.md" <<'EOF'
# 工具包来源与授权文件

在 tools 目录运行 sha256sum -c ../NOTICES/SHA256SUMS 可核对文件内容。

## udocker 执行工具

udocker 1.3.17 的配置指定 udocker-englib 1.2.11。离线包保留原始 tar.gz。
englib/ 中包含原包 udocker_dir/doc/ 的各工具授权和说明，分别适用于
PRoot、Patchelf、crun、runc、Fakechroot 与 udocker 等组件。

- 原始配置 https://github.com/indigo-dc/udocker/blob/1.3.17/udocker/config.py
- 主下载 https://download.a.incd.pt/udocker/udocker-englib-1.2.11.tar.gz
- 备用下载 https://raw.githubusercontent.com/jorge-lip/udocker-builds/master/tarballs/udocker-englib-1.2.11.tar.gz
- 构建及源码索引 https://github.com/jorge-lip/udocker-builds

## 运行库

curl、file、magic.mgc、musl 和依赖来自 Alpine 3.22，版本与授权见 alpine-*.txt。
发行源码 https://gitlab.alpinelinux.org/alpine/aports/-/tree/3.22-stable/main
公有 CA 证书来自 Ubuntu ca-certificates 包的 /usr/share/ca-certificates/mozilla/*.crt。
EOF
