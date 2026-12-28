"""昇腾部署的标准设备与驱动路径。"""

import re

ASCEND_A3_PATTERN = re.compile(r"(?:910C\d*|A3|9362|9391)\b", re.IGNORECASE)


def ascend_chip_name(name: str, variant: str) -> str:
    """部分 910 驱动只在 NPU Name 给出具体型号。"""
    if name != "Ascend910" or not variant or variant in ("-", "N/A", "Unknown"):
        return name
    return f"Ascend910_{variant}" if variant.isdecimal() else variant


ASCEND_DRIVER = "/usr/local/Ascend/driver"
ASCEND_TOOLS = ("/usr/local/dcmi", "/usr/local/bin/npu-smi", "/etc/ascend_install.info")
ASCEND_DRIVER_MOUNTS = [
    f"{path}:{path}:ro" for path in (f"{ASCEND_DRIVER}/lib64", f"{ASCEND_DRIVER}/version.info", *ASCEND_TOOLS)
]


def ascend_devices(indices: list[int]) -> list[str]:
    names = [f"davinci{i}" for i in indices] + ["davinci_manager", "devmm_svm", "hisi_hdc"]
    return [f"/dev/{name}:/dev/{name}:rwm" for name in names]
