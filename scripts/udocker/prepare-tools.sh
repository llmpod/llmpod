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
export LD_LIBRARY_PATH="$lib${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}"
export CURL_CA_BUNDLE="${CURL_CA_BUNDLE:-$lib/ca-certificates.crt}"
exec "$lib/curl.bin" "$@"
EOF
cat > "$tools/bin/file" <<'EOF'
#!/bin/sh
lib="$(CDPATH= cd -- "$(dirname -- "$0")/../lib" && pwd)" || exit 1
export LD_LIBRARY_PATH="$lib${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}"
export MAGIC="$lib/magic.mgc"
exec "$lib/file.bin" "$@"
EOF
chmod 755 "$tools"/bin/{curl,file}
cp /usr/bin/file "$tools/lib/file.bin"
cp /usr/bin/curl "$tools/lib/curl.bin"
cp /usr/lib/file/magic.mgc "$tools/lib/"
# Only Mozilla's public trust roots from the Ubuntu package, never local CAs.
cat /usr/share/ca-certificates/mozilla/*.crt > "$tools/lib/ca-certificates.crt"

# Difference between ldd for /usr/bin/{curl,file} and ldconfig -p on stock
# Ubuntu 24.04 amd64, image digest in the notes. No glibc or loader bundled.
libs=(
  libbrotlicommon.so.1 libbrotlidec.so.1 libcurl.so.4 libgssapi_krb5.so.2
  libk5crypto.so.3 libkeyutils.so.1 libkrb5.so.3 libkrb5support.so.0
  liblber.so.2 libldap.so.2 libmagic.so.1 libnghttp2.so.14 libpsl.so.5
  librtmp.so.1 libsasl2.so.2 libssh.so.4
)
for name in "${libs[@]}"; do
  cp -L "/usr/lib/x86_64-linux-gnu/$name" "$tools/lib/$name"
done

pkgs=(
  ca-certificates curl file libbrotli1 libcurl4t64 libgssapi-krb5-2 libk5crypto3
  libkeyutils1 libkrb5-3 libkrb5support0 libldap2 libmagic-mgc libmagic1t64
  libnghttp2-14 libpsl5t64 librtmp1 libsasl2-2 libssh-4
)
for pkg in "${pkgs[@]}"; do
  cp -L "/usr/share/doc/$pkg/copyright" "$notices/ubuntu/$pkg.copyright"
done
dpkg-query -W -f='${binary:Package}\t${Version}\t${source:Package}\t${source:Version}\n' "${pkgs[@]}" > "$notices/ubuntu/packages.tsv"
cp -L /usr/share/common-licenses/* "$notices/common-licenses/"
(cd "$tools" && sha256sum bin/* lib/* *.tar.gz) > "$notices/SHA256SUMS"
cat > "$notices/README.md" <<'EOF'
# 工具包来源与授权文件

本目录仅记录 tools 目录中的运行工具，适用于 Ubuntu 24.04 amd64。
本次测试所用基础镜像为 ubuntu@sha256:008173c23f95b170204355c12626cb5a965d779a7e1283b09e9cffbb1bf33ca3。
在 tools 目录运行 sha256sum -c ../NOTICES/SHA256SUMS 可核对文件内容。

## udocker 执行工具

udocker 1.3.17 的配置指定 udocker-englib 1.2.11。离线包保留原始 tar.gz。
englib/ 中包含原包 udocker_dir/doc/ 的各工具授权和说明，分别适用于
PRoot、Patchelf、crun、runc、Fakechroot 与 udocker 等组件。

- 原始配置 https://github.com/indigo-dc/udocker/blob/1.3.17/udocker/config.py
- 主下载 https://download.a.incd.pt/udocker/udocker-englib-1.2.11.tar.gz
- 备用下载 https://raw.githubusercontent.com/jorge-lip/udocker-builds/master/tarballs/udocker-englib-1.2.11.tar.gz
- 构建及源码索引 https://github.com/jorge-lip/udocker-builds

## Ubuntu 文件

curl、file、共享库和 magic.mgc 由 Ubuntu 24.04 amd64 的发行版包提供。
公有 CA 证书合并自 ca-certificates 包的 /usr/share/ca-certificates/mozilla/*.crt。
ubuntu/packages.tsv 各列依次记录二进制包名、版本、源包名与源包版本。
ubuntu/*.copyright 保存各包的完整版权声明和许可条款。
common-licenses/ 收录这些文件引用的发行版通用许可证。
可从 https://launchpad.net/ubuntu/+source/ 查阅各源包与对应版本。

该目录记录测试工具来源。正式再分发时还应逐项核对各组件的许可条件，
包括适用的源码提供要求，以及 Python 运行环境和应用本身的第三方许可。
EOF
