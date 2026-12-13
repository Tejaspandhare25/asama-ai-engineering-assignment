import pytest
from assistant import HardwareAssistant
from tools import SecurityViolationError, _run_allowlisted


def test_blocks_unauthorized_command():
    with pytest.raises(SecurityViolationError):
        _run_allowlisted("rm -rf /")


def test_blocks_shell_injection_in_tool_registry():
    bot = HardwareAssistant(mock=True)
    res = bot.execute_tool("get_cpu_info; cat /etc/shadow")
    assert "error" in res
    assert "Security Block" in res["error"]


def test_ram_upgrade_answer_grounded():
    bot = HardwareAssistant(mock=True)
    ans = bot.ask("Can I add more RAM, and how much?")
    assert "16.0 GB" in ans
    assert "1 of 2 slots" in ans
    assert "64 GB" in ans
