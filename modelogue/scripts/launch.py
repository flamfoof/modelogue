# SPDX-License-Identifier: MPL-2.0
"""Open the dashboard with one click, and reuse one that is already running."""
import hashlib
import json
import os
import subprocess
import sys
import time
import webbrowser
from http.client import HTTPException
from pathlib import Path
from urllib.request import ProxyHandler, Request, build_opener

import scopes

SCRIPT = Path(__file__).resolve().parent / "dashboard.py"
SITE = SCRIPT.parent.parent / "dashboard"
WINDOWS_SHORTCUT = """
$ErrorActionPreference = 'Stop'
$folder = if ($env:MODELOGUE_FOLDER) { $env:MODELOGUE_FOLDER } else { [Environment]::GetFolderPath('Desktop') }
$path = Join-Path $folder 'Modelogue.lnk'
$link = (New-Object -ComObject WScript.Shell).CreateShortcut($path)
if ((Test-Path -LiteralPath $path) -and $link.Arguments -notlike '*dashboard.py*') { throw "$path already exists" }
$link.TargetPath = $env:MODELOGUE_PYTHON
$link.Arguments = '"' + $env:MODELOGUE_SCRIPT + '" --open'
$link.WorkingDirectory = $env:MODELOGUE_START
$link.IconLocation = $env:MODELOGUE_ICON
$link.Description = 'Read Modelogue conversations'
$link.Save()
[Console]::OutputEncoding = [Text.Encoding]::UTF8
$path
"""


def fail(message):
    """Exit with a message, in a window when a shortcut left no terminal to print it in."""
    if sys.stderr is None and os.name == "nt":
        import ctypes
        ctypes.windll.user32.MessageBoxW(None, message, "Modelogue", 0x10)
    raise SystemExit(message)


def build():
    """Identify the installed code, so an update is not hidden behind an older running dashboard."""
    digest = hashlib.sha256()
    for path in sorted([*SCRIPT.parent.glob("*.py"), *SITE.iterdir()]):
        digest.update(path.name.encode() + path.read_bytes())
    return digest.hexdigest()


def record():
    return scopes.home() / "dashboard-open.json"


def share(address):
    """Remember the address for the next launch. It gives access to nothing the same user cannot already read."""
    draft = record().with_name(f"dashboard-open.{os.getpid()}.tmp")
    with os.fdopen(os.open(draft, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w", encoding="utf-8") as file:
        json.dump(dict(address=address, build=build()), file)
    os.replace(draft, record())


def show(address):
    webbrowser.open(address)


def running():
    """Return the address and build of the dashboard that was started last, if it still answers."""
    try:
        known = json.loads(record().read_text(encoding="utf-8"))
        address, _ = known["address"], known["build"]
        if not address.startswith("http://127.0.0.1:"):
            return None
        with build_opener(ProxyHandler({})).open(address, timeout=3) as response:
            return known if b"Modelogue" in response.read() else None
    except (OSError, HTTPException, ValueError, KeyError, TypeError, AttributeError):
        return None


def reuse(place):
    """Return the address of a dashboard of this version that is already running, or None."""
    known = running()
    return f"{known['address']}#{place}" if known and known["build"] == build() else None


def leave(address):
    """Ask a dashboard to stop. Return True if it agreed, which those from before v0.14.23 cannot.

    Only the secret address identifies it. A process ID could belong to another program by now."""
    request = Request(address + "quit", b"null", {"Origin": "/".join(address.split("/")[:3])})
    try:
        with build_opener(ProxyHandler({})).open(request, timeout=3) as response:
            return response.status == 204
    except (OSError, HTTPException):
        return False


def retire():
    """Ask a dashboard from another version to stop, so the new one gets its port. Return True if it agreed."""
    known = running()
    return bool(known) and known["build"] != build() and leave(known["address"])


def stop():
    known = running()
    if not known:
        return "No dashboard is running"
    if not leave(known["address"]):
        raise ValueError("The dashboard that is running does not stop on request. Close its terminal instead")
    return "Stopped the dashboard"


def stop_when_unused(server, minutes=60, step=30):
    """Stop the server once no page has asked for anything. Counting steps ignores time spent asleep."""
    quiet = 0
    while quiet * step < minutes * 60:
        time.sleep(step)
        quiet = 0 if server.used else quiet + 1
        server.used = False
    server.shutdown()


def quoted(text):
    """Quote one argument of a desktop entry's Exec line."""
    escaped = "".join("\\" + char if char in '\\"`$' else char for char in text)
    # The file format reads backslashes once more before the quotes are read.
    return '"' + escaped.replace("\\", "\\\\").replace("%", "%%") + '"'


def shortcut(folder=None):
    """Create a shortcut for the current folder's inbox and return its path."""
    start = str(Path.cwd())
    if os.name == "nt":
        # pythonw opens no console window. Values travel as variables, so no path can become a command.
        quiet = Path(sys.executable).with_name("pythonw.exe")
        env = dict(os.environ, MODELOGUE_PYTHON=str(quiet if quiet.exists() else sys.executable),
                   MODELOGUE_SCRIPT=str(SCRIPT), MODELOGUE_START=start, MODELOGUE_ICON=str(SITE / "icon.ico"),
                   MODELOGUE_FOLDER=str(folder or ""))
        result = subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", WINDOWS_SHORTCUT],
                                env=env, capture_output=True, encoding="utf-8", errors="replace")
        if result.returncode:
            raise ValueError(f"Could not create the shortcut: {result.stderr.strip()}")
        return result.stdout.strip()
    if not sys.platform.startswith("linux"):
        raise ValueError("Shortcuts work on Windows and Linux. Use --open here")
    path = Path(folder or Path.home() / ".local/share/applications") / "modelogue.desktop"
    if path.exists() and "dashboard.py" not in path.read_text(encoding="utf-8", errors="replace"):
        raise ValueError(f"{path} already exists")
    if "\n" in start + str(SCRIPT) + sys.executable:
        raise ValueError("The folder name contains a line break")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("[Desktop Entry]\nType=Application\nName=Modelogue\nComment=Read Modelogue conversations\n"
                    f"Exec={quoted(sys.executable)} {quoted(str(SCRIPT))} --open\nPath={start}\n"
                    f"Icon={SITE / 'icon.ico'}\nTerminal=false\n", encoding="utf-8")
    return str(path)
