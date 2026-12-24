#!/usr/bin/env bash
# Assemble runtime tools on an Ubuntu 24.04 amd64 build machine with distribution
# packages curl, file, ca-certificates and their normal dependencies installed.
# Usage: [ENG_LIB=/path/to/udocker-englib-1.2.11.tar.gz] ./prepare-tools.sh OUT
set -euo pipefail
export LC_ALL=C
umask 022
if [[ $# != 1 ]]; then echo 'Usage: prepare-tools.sh OUT' >&2; exit 2; fi
. /etc/os-release
if [[ $ID != ubuntu || $VERSION_ID != 24.04 || $(dpkg --print-architecture) != amd64 ]]; then
  echo 'Build on Ubuntu 24.04 amd64' >&2
  exit 1
fi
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
if [[ -n ${ENG_LIB:-} ]]; then
  cp -L -- "$ENG_LIB" "$tools/$name"
else
  /usr/bin/curl --proto '=https' -fsSL --retry 2 -o "$tools/$name" "$primary" ||
    /usr/bin/curl --proto '=https' -fsSL --retry 2 -o "$tools/$name" "$mirror"
fi
(cd "$tools" && echo "$sha256  $name" | sha256sum -c -)
[[ "$(tar -xOf "$tools/$name" udocker_dir/lib/VERSION)" == 1.2.11 ]]
tar --no-same-owner --no-same-permissions -xzf "$tools/$name" -C "$notices/englib" --strip-components=2 udocker_dir/doc
cat > "$tools/bin/curl" <<'EOF'
#!/bin/sh
lib="$(CDPATH= cd -- "$(dirname -- "$0")/../lib" && pwd)" || exit 1
export CURL_CA_BUNDLE="${CURL_CA_BUNDLE:-$lib/ca-certificates.crt}"
exec "$lib/ld-musl-x86_64.so.1" --library-path "$lib" "$lib/curl.bin" "$@"
EOF
cat > "$tools/bin/file" <<'EOF'
#!/bin/sh
lib="$(CDPATH= cd -- "$(dirname -- "$0")/../lib" && pwd)" || exit 1
export MAGIC="$lib/magic.mgc"
exec "$lib/ld-musl-x86_64.so.1" --library-path "$lib" "$lib/file.bin" "$@"
EOF
chmod 755 "$tools"/bin/{curl,file}
# Use a private musl loader so neither command links to the container's glibc.
docker run --rm --platform linux/amd64 -v "$out:/out" alpine@sha256:5291449c3df73caf6ed85e649dec1b9e818b39a5d8c871e97afc13e9cd5e8fa8 sh -ec '
    apk add --no-cache curl=8.14.1-r4 file=5.46-r2
    apk info -v | sort > /out/NOTICES/alpine-packages.txt
    apk info --license > /out/NOTICES/alpine-licenses.txt
    cd /out/tools/lib
    cp /lib/ld-musl-x86_64.so.1 .
    cp /usr/bin/curl curl.bin
    cp /usr/bin/file file.bin
    cp /usr/share/misc/magic.mgc .
    ldd /usr/bin/file > /tmp/libraries
    ldd /usr/bin/curl >> /tmp/libraries
    awk "\$3 ~ /^\\/usr\\/lib/ {print \$3}" /tmp/libraries | sort -u | while read -r lib; do cp -L "$lib" .; done
'
cat /usr/share/ca-certificates/mozilla/*.crt > "$tools/lib/ca-certificates.crt"
cp /usr/share/doc/ca-certificates/copyright "$notices/ubuntu/ca-certificates.copyright"
"$tools/bin/curl" --version
"$tools/bin/file" "$tools/lib/curl.bin" | grep ELF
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
