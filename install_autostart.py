"""
Installs Plainspoken to auto-start with Windows via a shortcut in the Startup folder.
Run once: python install_autostart.py [--cleanup] [--remove]
"""

import os
import sys
import argparse


def get_startup_folder() -> str:
    return os.path.join(
        os.environ["APPDATA"],
        "Microsoft",
        "Windows",
        "Start Menu",
        "Programs",
        "Startup",
    )


def get_pythonw() -> str:
    """Get pythonw.exe path for windowless execution."""
    base = os.path.dirname(sys.executable)
    pythonw = os.path.join(base, "pythonw.exe")
    if os.path.exists(pythonw):
        return pythonw
    return sys.executable


def create_vbs_launcher(cleanup: bool = False):
    """Create a VBS launcher that starts Plainspoken without a console window."""
    flow_dir = os.path.dirname(os.path.abspath(__file__))
    flow_script = os.path.join(flow_dir, "run.py")
    pythonw = get_pythonw()

    cmd = f'"{pythonw}" "{flow_script}"'

    # VBS script to launch without console
    vbs_content = f'''Set WshShell = CreateObject("WScript.Shell")
WshShell.Run "{cmd}", 0, False
'''

    startup = get_startup_folder()
    vbs_path = os.path.join(startup, "Plainspoken.vbs")

    with open(vbs_path, "w") as f:
        f.write(vbs_content)

    print(f"[OK] Auto-start instalado en: {vbs_path}")
    print(f"     Comando: {cmd}")
    return vbs_path


def remove_autostart():
    startup = get_startup_folder()
    vbs_path = os.path.join(startup, "Plainspoken.vbs")
    if os.path.exists(vbs_path):
        os.remove(vbs_path)
        print(f"[OK] Auto-start removido: {vbs_path}")
    else:
        print("[INFO] No se encontro auto-start configurado")


def main():
    parser = argparse.ArgumentParser(description="Install/remove Plainspoken auto-start")
    parser.add_argument("--cleanup", action="store_true", help="Enable Claude cleanup on auto-start")
    parser.add_argument("--remove", action="store_true", help="Remove auto-start")
    args = parser.parse_args()

    if args.remove:
        remove_autostart()
    else:
        create_vbs_launcher(cleanup=args.cleanup)


if __name__ == "__main__":
    main()
