"""
从机防火墙 — 自动开放监听端口

Windows: 通过 netsh 添加入站规则（需要管理员权限）
非 Windows: 提示用户手动配置
"""

import logging
import platform
import subprocess
import sys
import locale

logger = logging.getLogger("slave.firewall")

RULE_NAME = "Cloud PC Slave"


def _decode_output(value) -> str:
    if isinstance(value, str): return value
    if not value: return ""
    # netsh output encoding depends on Windows locale/console configuration.
    # Read bytes first: decoding must never kill subprocess reader threads.
    encodings = ["utf-8-sig"]
    if value.startswith((b'\xff\xfe', b'\xfe\xff')): encodings.insert(0, "utf-16")
    if platform.system() == "Windows":
        try:
            import ctypes
            encodings.append("cp" + str(ctypes.windll.kernel32.GetOEMCP()))
        except (AttributeError, OSError): pass
    encodings += [locale.getpreferredencoding(False), "gb18030"]
    for encoding in encodings:
        try: return value.decode(encoding)
        except (UnicodeError, LookupError): pass
    return value.decode("utf-8", errors="replace")


def _run(cmd, timeout):
    result = subprocess.run(cmd, capture_output=True, timeout=timeout)
    return result.returncode, _decode_output(result.stdout), _decode_output(result.stderr)


def _rule_name(port):
    port = int(port)
    if not 1 <= port <= 65535: raise ValueError("invalid firewall port")
    return f"{RULE_NAME} TCP {port}"


def open_port(port: int) -> bool:
    """尝试开放 TCP 端口，返回是否成功"""
    if platform.system() == "Windows":
        return _open_port_windows(port)
    else:
        logger.info(f"Please ensure port {port} is open in your firewall")
        return True  # 不阻塞启动


def _open_port_windows(port: int) -> bool:
    """Windows: netsh 添加防火墙规则"""
    name = _rule_name(port)
    # Port-specific names avoid accepting/removing a rule for another slave.
    try:
        code, stdout, stderr = _run(
            ["netsh", "advfirewall", "firewall", "show", "rule",
             f"name={name}"], timeout=5,
        )
        if code == 0 and name in stdout:
            logger.info(f"Firewall rule '{name}' already exists")
            return True
    except Exception:
        pass

    # 尝试添加规则
    cmd = [
        "netsh", "advfirewall", "firewall", "add", "rule",
        f"name={name}",
        f"dir=in",
        f"protocol=TCP",
        f"localport={port}",
        "action=allow",
    ]
    try:
        code, stdout, stderr = _run(cmd, timeout=10)
        if code == 0:
            logger.info(f"Firewall rule '{name}' added for port {port}")
            return True
        else:
            # 可能是权限不足
            detail = (stderr.strip() or stdout.strip())[:1000]
            if "admin" in detail.lower() or "0x5" in detail or "管理员" in detail or "提升" in detail:
                logger.warning(
                    f"Admin privileges required to open port {port}.\n"
                    f"  Run this in admin PowerShell:\n"
                    f"  New-NetFirewallRule -DisplayName '{name}' "
                    f"-Direction Inbound -LocalPort {port} -Protocol TCP -Action Allow"
                )
            else:
                logger.warning("Failed to add firewall rule: exit_code=%s output=%s", code, detail or "(no output)")
            return False
    except subprocess.TimeoutExpired:
        logger.warning("Firewall command timed out")
        return False
    except FileNotFoundError:
        # netsh 不可用（极老的系统）
        logger.warning("netsh not found, cannot configure firewall")
        return False
    except OSError as exc:
        logger.warning("Firewall command failed: %s", exc)
        return False


def close_port(port: int) -> bool:
    """删除防火墙规则，返回是否成功"""
    if platform.system() != "Windows":
        return True

    cmd = [
        "netsh", "advfirewall", "firewall", "delete", "rule",
        f"name={_rule_name(port)}",
    ]
    try:
        code, stdout, stderr = _run(cmd, timeout=10)
        if code == 0:
            logger.info(f"Firewall rule '{_rule_name(port)}' removed")
            return True
        else:
            logger.debug("Firewall cleanup exit_code=%s output=%s", code, (stderr or stdout).strip()[:1000])
            return False
    except Exception:
        return False
