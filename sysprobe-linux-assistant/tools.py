import json
import os
import re
import shutil
import subprocess
from typing import Any, Callable, Dict, List, Optional


class SecurityViolationError(Exception):
    """Raised when an unapproved tool or argument is requested."""


ALLOW_LIST_COMMANDS: Dict[str, List[str]] = {
    "get_cpu_info": ["lscpu"],
    "get_block_devices": ["lsblk", "-J", "-o", "NAME,SIZE,TYPE,MOUNTPOINT,MODEL,ROTA,TRAN"],
    "get_memory_summary": ["free", "-b"],
    "get_dmi_memory": ["dmidecode", "-t", "memory"],
    "get_pci_devices": ["lspci"],
}

MOCK_FIXTURES: Dict[str, Dict[str, Any]] = {
    "get_cpu_info": {
        "Architecture": "x86_64",
        "Model name": "13th Gen Intel(R) Core(TM) i7-13700H",
        "CPU(s)": "20",
        "Core(s) per socket": "14",
        "Thread(s) per core": "2",
        "source": "mock_fixture",
    },
    "get_memory_topology": {
        "total_installed_gb": 16.0,
        "maximum_capacity": "64 GB",
        "total_slots": 2,
        "used_slots": 1,
        "free_slots": 1,
        "installed_modules": [{"slot": "DIMM 0", "size": "16 GB", "type": "DDR5", "speed": "4800 MT/s"}],
        "source": "mock_fixture",
    },
    "get_storage_devices": {
        "devices": [
            {
                "name": "nvme0n1",
                "size": "512G",
                "model": "Samsung MZVL2512HCJQ",
                "transport": "nvme",
                "is_nvme": True,
                "is_ssd": True,
            }
        ],
        "source": "mock_fixture",
    },
    "get_gpu_info": {
        "gpus": [
            "00:02.0 VGA compatible controller: Intel Corporation Raptor Lake-P [Iris Xe Graphics]",
            "01:00.0 3D controller: NVIDIA Corporation AD107M [GeForce RTX 4060 Max-Q / Mobile]",
        ],
        "source": "mock_fixture",
    },
}


def discover_available_binaries() -> Dict[str, bool]:
    return {
        tool: shutil.which(cmd[0]) is not None
        for tool, cmd in ALLOW_LIST_COMMANDS.items()
    }


def _run_allowlisted(tool_key: str, use_sudo: bool = False) -> str:
    if tool_key not in ALLOW_LIST_COMMANDS:
        raise SecurityViolationError(f"Blocked unauthorized command key: {tool_key}")

    base_cmd = ALLOW_LIST_COMMANDS[tool_key]
    binary_path = shutil.which(base_cmd[0])
    if not binary_path:
        raise FileNotFoundError(f"Utility '{base_cmd[0]}' is not installed on this system.")

    cmd = [binary_path] + base_cmd[1:]
    if use_sudo:
        sudo_path = shutil.which("sudo")
        if not sudo_path:
            raise PermissionError("sudo is not available for privileged inspection.")
        cmd = [sudo_path, "-n"] + cmd

    result = subprocess.run(
        cmd,
        capture_output=True,
        text=True,
        check=True,
        timeout=5,
        shell=False,
    )
    return result.stdout


def get_cpu_info(mock: bool = False) -> Dict[str, Any]:
    if mock:
        return MOCK_FIXTURES["get_cpu_info"]
    try:
        raw = _run_allowlisted("get_cpu_info")
        parsed: Dict[str, Any] = {"source": "lscpu"}
        for line in raw.splitlines():
            if ":" in line:
                k, v = line.split(":", 1)
                parsed[k.strip()] = v.strip()
        return parsed
    except Exception as exc:
        if os.path.exists("/proc/cpuinfo"):
            with open("/proc/cpuinfo", "r", encoding="utf-8") as f:
                text = f.read()
            model = re.search(r"model name\s*:\s*(.+)", text)
            cores = len(re.findall(r"^processor\s*:", text, flags=re.MULTILINE))
            return {
                "Model name": model.group(1).strip() if model else "Unknown",
                "CPU(s)": str(cores),
                "source": "/proc/cpuinfo (fallback)",
            }
        return {"error": f"Unable to read CPU info: {exc}"}


def get_memory_topology(mock: bool = False) -> Dict[str, Any]:
    if mock:
        return MOCK_FIXTURES["get_memory_topology"]

    summary: Dict[str, Any] = {}
    try:
        free_out = _run_allowlisted("get_memory_summary")
        for line in free_out.splitlines():
            if line.startswith("Mem:"):
                parts = line.split()
                summary["total_installed_gb"] = round(int(parts[1]) / (1024**3), 2)
                summary["available_gb"] = round(int(parts[6]) / (1024**3), 2)
                break
    except Exception:
        if os.path.exists("/proc/meminfo"):
            with open("/proc/meminfo", "r", encoding="utf-8") as f:
                meminfo = f.read()
            match = re.search(r"MemTotal:\s*(\d+)\s*kB", meminfo)
            if match:
                summary["total_installed_gb"] = round(int(match.group(1)) / (1024**2), 2)

    dmi_raw: Optional[str] = None
    try:
        dmi_raw = _run_allowlisted("get_dmi_memory", use_sudo=False)
    except Exception:
        try:
            dmi_raw = _run_allowlisted("get_dmi_memory", use_sudo=True)
        except Exception:
            dmi_raw = None

    if dmi_raw:
        max_cap = re.search(r"Maximum Capacity:\s*(.+)", dmi_raw)
        blocks = dmi_raw.split("Memory Device")
        modules = []
        total_slots = 0
        for blk in blocks[1:]:
            size_m = re.search(r"^\s*Size:\s*(.+)$", blk, flags=re.MULTILINE)
            if not size_m:
                continue
            total_slots += 1
            size_val = size_m.group(1).strip()
            if "No Module Installed" not in size_val and size_val != "0 B":
                type_m = re.search(r"^\s*Type:\s*(.+)$", blk, flags=re.MULTILINE)
                speed_m = re.search(r"^\s*Speed:\s*(.+)$", blk, flags=re.MULTILINE)
                locator_m = re.search(r"^\s*Locator:\s*(.+)$", blk, flags=re.MULTILINE)
                modules.append(
                    {
                        "slot": locator_m.group(1).strip() if locator_m else f"Slot {total_slots}",
                        "size": size_val,
                        "type": type_m.group(1).strip() if type_m else "Unknown",
                        "speed": speed_m.group(1).strip() if speed_m else "Unknown",
                    }
                )
        summary.update(
            {
                "maximum_capacity": max_cap.group(1).strip() if max_cap else "Unknown",
                "total_slots": total_slots,
                "used_slots": len(modules),
                "free_slots": max(0, total_slots - len(modules)),
                "installed_modules": modules,
                "source": "dmidecode + free",
            }
        )
    else:
        summary.update(
            {
                "maximum_capacity": "Unavailable (requires root/sudo access to dmidecode)",
                "total_slots": "Unknown",
                "free_slots": "Unknown",
                "source": "unprivileged (/proc/meminfo or free) - slot details require sudo dmidecode",
            }
        )

    return summary


def get_storage_devices(mock: bool = False) -> Dict[str, Any]:
    if mock:
        return MOCK_FIXTURES["get_storage_devices"]
    try:
        raw = _run_allowlisted("get_block_devices")
        data = json.loads(raw)
        disks = []
        for dev in data.get("blockdevices", []):
            if dev.get("type") == "disk":
                tran = (dev.get("tran") or "").lower()
                name = dev.get("name", "")
                rota = dev.get("rota")
                is_nvme = tran == "nvme" or name.startswith("nvme")
                is_ssd = is_nvme or rota in (False, 0, "0")
                disks.append(
                    {
                        "name": name,
                        "size": dev.get("size"),
                        "model": (dev.get("model") or "Unknown").strip(),
                        "transport": tran or "unknown",
                        "is_nvme": is_nvme,
                        "is_ssd": is_ssd,
                    }
                )
        return {"devices": disks, "source": "lsblk"}
    except Exception as exc:
        return {"error": f"Unable to inspect block devices: {exc}"}


def get_gpu_info(mock: bool = False) -> Dict[str, Any]:
    if mock:
        return MOCK_FIXTURES["get_gpu_info"]
    try:
        raw = _run_allowlisted("get_pci_devices")
        gpus = [
            line.strip()
            for line in raw.splitlines()
            if any(tag in line for tag in ("VGA compatible controller", "3D controller", "Display controller"))
        ]
        return {"gpus": gpus, "source": "lspci"}
    except Exception as exc:
        return {"error": f"Unable to inspect PCI GPU devices: {exc}"}


TOOL_REGISTRY: Dict[str, Callable[..., Dict[str, Any]]] = {
    "get_cpu_info": get_cpu_info,
    "get_memory_topology": get_memory_topology,
    "get_storage_devices": get_storage_devices,
    "get_gpu_info": get_gpu_info,
}

TOOL_SCHEMAS = [
    {
        "type": "function",
        "function": {
            "name": "get_cpu_info",
            "description": "Get CPU architecture, model name, core count, and thread count.",
            "parameters": {"type": "object", "properties": {}, "required": []},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_memory_topology",
            "description": "Get installed RAM size, DDR type, speed, used/free physical RAM slots, and maximum supported board capacity.",
            "parameters": {"type": "object", "properties": {}, "required": []},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_storage_devices",
            "description": "Get physical disks, storage capacity, model names, SSD vs HDD status, and whether drives use NVMe.",
            "parameters": {"type": "object", "properties": {}, "required": []},
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_gpu_info",
            "description": "Get integrated and discrete GPU graphics controllers.",
            "parameters": {"type": "object", "properties": {}, "required": []},
        },
    },
]
