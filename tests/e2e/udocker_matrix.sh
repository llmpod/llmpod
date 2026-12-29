#!/bin/bash
# One distribution, isolated fresh Ubuntu containers. Run from project root.
set -euo pipefail
dist=$(realpath "${1:?distribution directory}")
version=${2:-$(awk -F'"' '/^__version__ = /{print $2;exit}' llmpod/__init__.py)}
case "$(uname -m)" in
    x86_64) arch=amd64 marker=RUNTIME ;;
    aarch64|arm64) arch=arm64 marker=RUNTIME.arm64 ;;
    *) echo "Unsupported architecture" >&2; exit 2 ;;
esac
id=$(tar xOf "$dist/llmpod-node-$version-src.tar.gz" "src/$marker")
[[ $id =~ ^[a-f0-9]{64}$ ]]
work=$(mktemp -d)
trap 'rm -r -- "$work"' EXIT
chmod 755 "$work"
tar -C "$work" -xzf "$dist/llmpod-runtime-$id-linux-$arch.tar.gz" runtime
openssl req -x509 -newkey rsa:2048 -nodes -days 1 -subj /CN=localhost -addext subjectAltName=IP:127.0.0.1 \
    -keyout "$work/key.pem" -out "$work/cert.pem" 2>/dev/null
chmod 644 "$work/key.pem"
install -m644 tests/e2e/{udocker_matrix.py,udocker_decommission.py,udocker_whiteouts.py} "$work/"
python3 - "$version" "$work" <<'PY'
import sys
from pathlib import Path
template=Path("scripts/udocker/addnode.sh").read_text()
wrapper=Path("scripts/addnode_auto.sh").read_text()
template=wrapper.replace("{{native_script}}",template).replace("{{docker_script}}","exit 33")
values=dict(node_version=sys.argv[1],root_launcher=Path("scripts/udocker/root-launcher").read_text(),
            manager_ws_url="ws://127.0.0.1:18765/ws/node",release_url="https://127.0.0.1:18443",
            cluster_id="1",network_mode="tunnel",model_dir="/data/models",node_ip="192.0.2.8",
            addnode_ui=Path("scripts/addnode_ui.sh").read_text(),
            node_token="fixture",bootstrap_token="test-only",container_name="test-node",ignored="额外挂载")
for key,value in values.items():
    template=template.replace("{{"+key+"}}",value)
Path(sys.argv[2],"install").write_text(template)
PY
for os in ${UBUNTU_VERSIONS:-20.04 22.04 24.04}; do
    echo "Testing ubuntu:$os"
    docker run --rm --network none --user 1000:1000 --cap-drop=ALL --security-opt=no-new-privileges \
        --tmpfs /usr/local/bin:exec,uid=1000,mode=0755,size=1m \
        -v "$work:/fixture:ro" -v "$dist:/dist:ro" -e INITIAL_VERSION="$version" -e UBUNTU_VERSION="$os" -e HOME=/tmp/user -e LLMPOD_NODE_RELEASE_CA=/fixture/cert.pem \
        -e NODE_ARCH="$arch" "ubuntu:$os" /fixture/runtime/python/bin/python3 -B /fixture/udocker_matrix.py
done
