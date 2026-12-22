# SPDX-License-Identifier: MPL-2.0
"""Find and start local programs without letting the current project choose them."""
import os
import re
import shutil
import signal
import subprocess


def find(name):
    """Look up a program on PATH. Python and Windows also search the current folder, where a project could plant one."""
    if os.name != "nt" or os.path.dirname(name):
        return shutil.which(name)
    extensions = [part for part in os.environ.get("PATHEXT", ".COM;.EXE;.BAT;.CMD").lower().split(";") if part]
    if os.path.splitext(name)[1].lower() in extensions:
        extensions = [""]
    for folder in os.environ.get("PATH", "").split(os.pathsep):
        folder = folder.strip('"')
        for extension in extensions if os.path.isabs(folder) else ():
            if os.path.isfile(path := os.path.join(folder, name + extension)):
                return path
    return None


def protected():
    """Environment that stops Windows batch files from starting programs found in the current folder."""
    return dict(os.environ, NoDefaultCurrentDirectoryInExePath="1")


def is_batch(program):
    return os.name == "nt" and program.lower().endswith((".cmd", ".bat"))


def check_arguments(program, arguments):
    """Batch files reparse their arguments, so cmd.exe would act on these characters."""
    if is_batch(program):
        for part in arguments:
            quoted = " " in part or "\t" in part
            if re.search(r'[%"\r\n]', part) or (not quoted and re.search(r"[&|<>^]", part)):
                raise ValueError(f"{os.path.basename(program)} is a batch file, which cannot receive {part!r} safely. "
                                 "Avoid special characters in the text or path.")


def command_line(command):
    """Quote a batch file's own path, which Python leaves bare unless it contains spaces."""
    if is_batch(command[0]):
        return f'"{command[0]}" {subprocess.list2cmdline(command[1:])}'
    return command


def launch(command, *, timeout, **options):
    """Run a client, and stop everything it started if it takes too long."""
    process = subprocess.Popen(command_line(command), start_new_session=os.name != "nt", **options)
    try:
        process.wait(timeout)
    except BaseException:
        # Stopping a launcher script alone leaves the client behind it running and spending.
        if os.name == "nt":
            taskkill = os.path.join(os.environ["SYSTEMROOT"], "System32", "taskkill.exe")
            subprocess.run([taskkill, "/T", "/F", "/PID", str(process.pid)], capture_output=True)
        else:
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
        process.kill()
        process.wait()
        raise
    return process
