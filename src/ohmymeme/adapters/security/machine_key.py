import os


def get_machine_id() -> str:
    # 读取机器标识以派生本机密钥。
    import platform

    node = platform.node()
    for path in ("/etc/machine-id", "/var/lib/dbus/machine-id"):
        if os.path.exists(path):
            try:
                with open(path) as file:
                    node += file.read().strip()
            except OSError:
                pass
    if os.name == "nt":
        try:
            import winreg

            with winreg.OpenKey(
                winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Cryptography"
            ) as key:
                node += winreg.QueryValueEx(key, "MachineGuid")[0]
        except Exception:
            pass
    return node
