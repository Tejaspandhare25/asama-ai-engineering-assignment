import argparse
import json
import os
from typing import Any, Dict, List

import httpx
from rich.console import Console
from rich.panel import Panel
from tools import TOOL_REGISTRY, TOOL_SCHEMAS, discover_available_binaries

console = Console()

SYSTEM_PROMPT = """You are a strictly grounded local Linux Hardware Q&A Assistant.
Rules:
1. Never guess or hallucinate hardware specs. Rely ONLY on JSON returned by your inspection tools.
2. If a field says 'Unavailable' or 'Unknown' (for example, when sudo dmidecode permissions are missing), clearly state what you do know and explain what privilege/tool is missing rather than guessing.
3. Keep answers concise, clear, and directly responsive to the user's question."""


class HardwareAssistant:
    def __init__(self, mock: bool = False):
        self.mock = mock
        self.cache: Dict[str, Dict[str, Any]] = {}
        self.history: List[Dict[str, Any]] = [{"role": "system", "content": SYSTEM_PROMPT}]
        self.api_base = os.getenv("LLM_API_BASE", "http://127.0.0.1:11434/v1")
        self.api_key = os.getenv("LLM_API_KEY", "ollama")
        self.model = os.getenv("LLM_MODEL", "qwen2.5:7b-instruct")

    def execute_tool(self, name: str) -> Dict[str, Any]:
        if name not in TOOL_REGISTRY:
            return {"error": f"Security Block: Tool '{name}' is not in the allow-list."}
        if name not in self.cache:
            self.cache[name] = TOOL_REGISTRY[name](mock=self.mock)
        return self.cache[name]

    def _rule_based_fallback(self, user_query: str) -> str:
        q = user_query.lower()
        if any(w in q for w in ("ram", "memory", "slot", "upgrade")):
            data = self.execute_tool("get_memory_topology")
            if data.get("total_slots") != "Unknown":
                return (
                    f"You have {data.get('total_installed_gb')} GB installed in "
                    f"{data.get('used_slots')} of {data.get('total_slots')} slots "
                    f"({data.get('free_slots')} free). Maximum supported capacity: "
                    f"{data.get('maximum_capacity')}. (Source: {data.get('source')})"
                )
            return (
                f"You have {data.get('total_installed_gb', 'Unknown')} GB of RAM installed. "
                f"Slot count and max capacity could not be read because `dmidecode` requires root/sudo privileges."
            )
        if any(w in q for w in ("ssd", "nvme", "disk", "storage", "drive")):
            data = self.execute_tool("get_storage_devices")
            devs = data.get("devices", [])
            if not devs:
                return "I could not detect any physical storage devices from system data."
            lines = [
                f"- {d['name']} ({d['size']}, {d['model']}): "
                f"{'NVMe SSD' if d['is_nvme'] else ('SATA/Other SSD' if d['is_ssd'] else 'HDD')}"
                for d in devs
            ]
            return "Detected storage devices:\n" + "\n".join(lines)
        if any(w in q for w in ("gpu", "graphics", "nvidia", "amd", "video")):
            data = self.execute_tool("get_gpu_info")
            gpus = data.get("gpus", [])
            return "Detected GPUs:\n" + "\n".join(f"- {g}" for g in gpus) if gpus else "No GPU details found."
        if any(w in q for w in ("cpu", "processor", "core", "thread")):
            data = self.execute_tool("get_cpu_info")
            return (
                f"CPU: {data.get('Model name', 'Unknown')} | "
                f"Cores/Threads: {data.get('CPU(s)', 'Unknown')} | "
                f"Arch: {data.get('Architecture', 'Unknown')}"
            )
        return "I don't know—please ask specifically about your CPU, RAM, storage/SSD, or GPU."

    def ask(self, user_query: str) -> str:
        self.history.append({"role": "user", "content": user_query})

        try:
            with httpx.Client(timeout=15.0) as client:
                resp = client.post(
                    f"{self.api_base}/chat/completions",
                    headers={"Authorization": f"Bearer {self.api_key}"},
                    json={
                        "model": self.model,
                        "messages": self.history,
                        "tools": TOOL_SCHEMAS,
                        "tool_choice": "auto",
                        "temperature": 0.0,
                    },
                )
                resp.raise_for_status()
                msg = resp.json()["choices"][0]["message"]
                self.history.append(msg)

                if msg.get("tool_calls"):
                    for tc in msg["tool_calls"]:
                        fn_name = tc["function"]["name"]
                        result = self.execute_tool(fn_name)
                        self.history.append(
                            {
                                "role": "tool",
                                "tool_call_id": tc["id"],
                                "content": json.dumps(result),
                            }
                        )
                    resp2 = client.post(
                        f"{self.api_base}/chat/completions",
                        headers={"Authorization": f"Bearer {self.api_key}"},
                        json={
                            "model": self.model,
                            "messages": self.history,
                            "temperature": 0.0,
                        },
                    )
                    resp2.raise_for_status()
                    final_text = resp2.json()["choices"][0]["message"]["content"]
                    self.history.append({"role": "assistant", "content": final_text})
                    return final_text

                return msg.get("content", "")
        except Exception:
            answer = self._rule_based_fallback(user_query)
            self.history.append({"role": "assistant", "content": answer})
            return answer


def main():
    parser = argparse.ArgumentParser(description="Local Linux Hardware Q&A Assistant")
    parser.add_argument("--mock", action="store_true", help="Run with mock hardware fixtures for demo/testing")
    args = parser.parse_args()

    bins = discover_available_binaries()
    console.print(
        Panel.fit(
            f"[bold cyan]Local Linux Hardware Q&A Assistant[/bold cyan]\n"
            f"Mode: {'MOCK DEMO' if args.mock else 'LIVE SYSTEM'} | Detected Tools: {bins}\n"
            f"Type 'exit' to quit.",
            border_style="cyan",
        )
    )

    bot = HardwareAssistant(mock=args.mock)
    while True:
        try:
            q = console.input("\n[bold green]You > [/bold green]").strip()
        except (EOFError, KeyboardInterrupt):
            break
        if not q or q.lower() in {"exit", "quit"}:
            break
        reply = bot.ask(q)
        console.print(f"[bold blue]Assistant > [/bold blue]{reply}")


if __name__ == "__main__":
    main()
