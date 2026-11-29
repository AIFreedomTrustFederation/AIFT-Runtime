"""Service-manager unit templates (printed for review, never installed silently)."""

from __future__ import annotations

import sys
from pathlib import Path


def systemd_user_unit(python: str, pkg_dir: Path, home: Path) -> str:
    return f"""[Unit]
Description=Aetherion local intelligence (loopback only)
After=default.target

[Service]
Type=simple
Environment=PYTHONPATH={pkg_dir}
Environment=AETHERION_HOME={home}
ExecStart={python} -m aetherion_bootstrap serve
Restart=on-failure
RestartSec=5
NoNewPrivileges=yes
PrivateTmp=yes
ProtectSystem=strict
ReadWritePaths={home}
RestrictAddressFamilies=AF_INET AF_INET6 AF_UNIX
IPAddressDeny=any
IPAddressAllow=localhost

[Install]
WantedBy=default.target
"""


def launchd_plist(python: str, pkg_dir: Path, home: Path) -> str:
    return f"""<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
  <key>Label</key><string>org.aift.aetherion</string>
  <key>ProgramArguments</key><array>
    <string>{python}</string><string>-m</string><string>aetherion_bootstrap</string><string>serve</string>
  </array>
  <key>EnvironmentVariables</key><dict>
    <key>PYTHONPATH</key><string>{pkg_dir}</string>
    <key>AETHERION_HOME</key><string>{home}</string>
  </dict>
  <key>RunAtLoad</key><true/>
  <key>KeepAlive</key><dict><key>SuccessfulExit</key><false/></dict>
  <key>StandardErrorPath</key><string>{home}/logs/launchd.err.log</string>
</dict></plist>
"""


def windows_task(python: str, pkg_dir: Path, home: Path) -> str:
    return (
        "REM Per-user logon task (no admin, no service account). Review before running.\n"
        f'setx AETHERION_HOME "{home}"\n'
        f'schtasks /Create /SC ONLOGON /TN "AIFT\\Aetherion" /RL LIMITED /TR '
        f'"cmd /c set PYTHONPATH={pkg_dir}&& \\"{python}\\" -m aetherion_bootstrap serve"\n'
    )


def render(kind: str, home: Path) -> str:
    pkg_dir = Path(__file__).resolve().parent.parent
    python = sys.executable
    if kind == "systemd":
        return systemd_user_unit(python, pkg_dir, home)
    if kind == "launchd":
        return launchd_plist(python, pkg_dir, home)
    if kind == "windows":
        return windows_task(python, pkg_dir, home)
    raise ValueError("kind: systemd | launchd | windows (Android uses the APK foreground service)")
