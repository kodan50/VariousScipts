#!/usr/bin/env python3
"""
depscan.py - guess what a .py / .sh script needs, and optionally install it.

Usage:
    python3 depscan.py AwesomeProject.py            # dry run: just report
    python3 depscan.py AwesomeProject.sh --install  # report, confirm, install
    python3 depscan.py script.py --install --yes    # no confirmation prompt

Python scripts: imports are parsed with `ast`, stdlib/local modules filtered
out, and the rest installed with pip into a venv (.venv next to the script).
Also looks for external programs called via subprocess/os.system.

Shell scripts: command names are extracted, builtins/missing-check applied,
and missing ones installed via the system package manager.

This is a best-effort heuristic. Always review the report.
"""
import argparse
import ast
import importlib.util
import os
import re
import shlex
import shutil
import subprocess
import sys
from pathlib import Path

# ---------------------------------------------------------------- mappings

# import name -> pip package name (only where they differ)
PIP_NAMES = {
    "cv2": "opencv-python", "PIL": "pillow", "yaml": "pyyaml",
    "sklearn": "scikit-learn", "bs4": "beautifulsoup4", "dotenv": "python-dotenv",
    "serial": "pyserial", "dateutil": "python-dateutil", "git": "gitpython",
    "Crypto": "pycryptodome", "jwt": "pyjwt", "OpenSSL": "pyopenssl",
    "usb": "pyusb", "magic": "python-magic", "skimage": "scikit-image",
    "attr": "attrs", "discord": "discord.py", "telegram": "python-telegram-bot",
    "docx": "python-docx", "pptx": "python-pptx", "fitz": "pymupdf",
    "MySQLdb": "mysqlclient", "psycopg2": "psycopg2-binary", "zmq": "pyzmq",
    "win32api": "pywin32", "gi": "PyGObject", "wx": "wxPython",
}

# command -> {package manager: package}. "*" is the default for all managers.
CMD_PKGS = {
    "dig": {"apt": "dnsutils", "pacman": "bind", "dnf": "bind-utils", "zypper": "bind-utils", "apk": "bind-tools", "brew": "bind"},
    "nslookup": {"apt": "dnsutils", "pacman": "bind", "dnf": "bind-utils", "zypper": "bind-utils", "apk": "bind-tools", "brew": "bind"},
    "convert": {"*": "imagemagick"}, "magick": {"*": "imagemagick"},
    "mogrify": {"*": "imagemagick"}, "identify": {"*": "imagemagick"},
    "rg": {"apt": "ripgrep", "*": "ripgrep"}, "fd": {"apt": "fd-find", "*": "fd"},
    "pip": {"apt": "python3-pip", "pacman": "python-pip", "dnf": "python3-pip", "zypper": "python3-pip", "apk": "py3-pip", "brew": "python"},
    "pip3": {"apt": "python3-pip", "pacman": "python-pip", "dnf": "python3-pip", "zypper": "python3-pip", "apk": "py3-pip", "brew": "python"},
    "python3": {"apt": "python3", "pacman": "python", "dnf": "python3", "zypper": "python3", "apk": "python3", "brew": "python"},
    "node": {"apt": "nodejs", "*": "nodejs", "brew": "node"},
    "npm": {"*": "npm"}, "pkill": {"apt": "procps", "*": "procps-ng", "brew": "proctools"},
    "ps": {"apt": "procps", "*": "procps-ng"}, "free": {"apt": "procps", "*": "procps-ng"},
    "ifconfig": {"apt": "net-tools", "*": "net-tools"}, "netstat": {"apt": "net-tools", "*": "net-tools"},
    "ip": {"apt": "iproute2", "pacman": "iproute2", "dnf": "iproute", "zypper": "iproute2", "apk": "iproute2"},
    "ss": {"apt": "iproute2", "pacman": "iproute2", "dnf": "iproute", "zypper": "iproute2", "apk": "iproute2"},
    "nc": {"apt": "netcat-openbsd", "pacman": "openbsd-netcat", "dnf": "nmap-ncat", "zypper": "netcat-openbsd", "apk": "netcat-openbsd", "brew": "netcat"},
    "7z": {"apt": "p7zip-full", "pacman": "p7zip", "dnf": "p7zip", "*": "p7zip"},
    "unzip": {"*": "unzip"}, "zip": {"*": "zip"}, "xmllint": {"apt": "libxml2-utils", "pacman": "libxml2", "dnf": "libxml2", "*": "libxml2"},
    "sqlite3": {"apt": "sqlite3", "pacman": "sqlite", "*": "sqlite"},
    "gcc": {"*": "gcc"}, "make": {"*": "make"}, "cmake": {"*": "cmake"},
    "pdftotext": {"apt": "poppler-utils", "pacman": "poppler", "dnf": "poppler-utils", "*": "poppler-utils"},
    "tesseract": {"apt": "tesseract-ocr", "*": "tesseract"},
    "docker": {"apt": "docker.io", "*": "docker"},
    "ffmpeg": {"*": "ffmpeg"}, "jq": {"*": "jq"}, "curl": {"*": "curl"}, "wget": {"*": "wget"},
    "git": {"*": "git"}, "rsync": {"*": "rsync"}, "tmux": {"*": "tmux"}, "htop": {"*": "htop"},
    "yq": {"*": "yq"}, "parallel": {"*": "parallel"}, "bc": {"*": "bc"}, "tree": {"*": "tree"},
    "nmap": {"*": "nmap"}, "socat": {"*": "socat"}, "fzf": {"*": "fzf"},
    "yt-dlp": {"*": "yt-dlp"}, "pandoc": {"*": "pandoc"}, "shellcheck": {"*": "shellcheck"},
}

# Commands we never try to install (builtins, keywords, always-present basics)
SKIP_CMDS = set("""
if then else elif fi for while until do done case esac in function select time
{ } ! [[ ]] [ ] . : source alias bg bind break builtin caller cd command compgen
complete continue declare dirs disown echo enable eval exec exit export false fc fg
getopts hash help history jobs kill let local logout mapfile popd printf pushd pwd
read readarray readonly return set shift shopt suspend test times trap true type
typeset ulimit umask unalias unset wait
ls cat cp mv rm mkdir rmdir touch chmod chown ln head tail sort uniq wc cut tr tee
grep sed awk find xargs date sleep env basename dirname readlink realpath mktemp
id whoami uname hostname df du tar gzip gunzip bash sh sudo yes expr seq stat
diff cmp od dd mount umount ping
""".split())

# ---------------------------------------------------------------- system

def detect_pm():
    for pm in ("apt-get", "pacman", "dnf", "zypper", "apk", "brew"):
        if shutil.which(pm):
            return "apt" if pm == "apt-get" else pm
    return None

def install_cmd(pm, pkgs):
    sudo = [] if (pm == "brew" or os.geteuid() == 0) else ["sudo"]
    return sudo + {
        "apt": ["apt-get", "install", "-y"],
        "pacman": ["pacman", "-S", "--needed", "--noconfirm"],
        "dnf": ["dnf", "install", "-y"],
        "zypper": ["zypper", "--non-interactive", "install"],
        "apk": ["apk", "add"],
        "brew": ["brew", "install"],
    }[pm] + pkgs

def pkg_for(cmd, pm):
    m = CMD_PKGS.get(cmd)
    if not m:
        return cmd  # best guess: package named after the command
    return m.get(pm, m.get("*", cmd))

# ---------------------------------------------------------------- python

def scan_python(path):
    src = path.read_text(errors="replace")
    tree = ast.parse(src, filename=str(path))
    stdlib = getattr(sys, "stdlib_module_names", set())
    mods, cmds = set(), set()
    local_dir = path.parent

    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            mods.update(a.name.split(".")[0] for a in node.names)
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            mods.add(node.module.split(".")[0])
        elif isinstance(node, ast.Call):
            fn = ast.unparse(node.func)
            if fn in ("shutil.which",) and node.args and isinstance(node.args[0], ast.Constant):
                cmds.add(str(node.args[0].value))
            elif fn.startswith("subprocess.") or fn in ("os.system", "os.popen"):
                if node.args:
                    a = node.args[0]
                    if isinstance(a, (ast.List, ast.Tuple)) and a.elts and isinstance(a.elts[0], ast.Constant):
                        cmds.add(str(a.elts[0].value))
                    elif isinstance(a, ast.Constant) and isinstance(a.value, str) and a.value.strip():
                        cmds.add(a.value.split()[0])

    third_party = set()
    for m in mods:
        if m in stdlib or m == "__future__":
            continue
        if (local_dir / f"{m}.py").exists() or (local_dir / m).is_dir():
            continue
        third_party.add(m)

    missing_py = sorted(m for m in third_party if importlib.util.find_spec(m) is None)
    cmds = {c for c in cmds if c not in SKIP_CMDS and re.fullmatch(r"[\w.+-]+", c)}
    return sorted(third_party), missing_py, sorted(cmds)

# ---------------------------------------------------------------- shell

def scan_shell(path):
    text = path.read_text(errors="replace")
    defined = set(re.findall(r"^\s*(?:function\s+)?([\w-]+)\s*\(\s*\)", text, re.M))
    defined |= set(re.findall(r"^\s*function\s+([\w-]+)", text, re.M))
    found = set()
    in_heredoc = None
    for line in text.splitlines():
        if in_heredoc:
            if line.strip() == in_heredoc:
                in_heredoc = None
            continue
        h = re.search(r"<<-?\s*['\"]?(\w+)['\"]?", line)
        line = re.sub(r"(^|\s)#.*$", "", line)
        # split into command segments, including $( ) and backticks
        for seg in re.split(r"\|\||&&|;|\||\$\(|\)|`|\(|&", line):
            seg = seg.strip()
            if not seg:
                continue
            try:
                toks = shlex.split(seg, posix=True)
            except ValueError:
                toks = seg.split()
            while toks and (re.match(r"^\w+=", toks[0]) or toks[0] in ("sudo", "exec", "time", "nohup", "env", "command", "xargs", "then", "do", "else", "!")):
                toks = toks[1:]
            if not toks:
                continue
            c = toks[0]
            if re.fullmatch(r"[a-zA-Z][\w.+-]*", c) and c not in SKIP_CMDS and c not in defined:
                found.add(c)
        if h:
            in_heredoc = h.group(1)
    missing = sorted(c for c in found if shutil.which(c) is None)
    return sorted(found), missing

# ---------------------------------------------------------------- main

def run(cmd):
    print("  $", " ".join(cmd))
    return subprocess.run(cmd).returncode == 0

def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("script")
    ap.add_argument("--install", action="store_true", help="actually install missing things")
    ap.add_argument("--yes", "-y", action="store_true", help="skip confirmation")
    args = ap.parse_args()

    path = Path(args.script).resolve()
    if not path.is_file():
        sys.exit(f"Not a file: {path}")

    pm = detect_pm()
    print(f"Script: {path.name}\nPackage manager: {pm or 'none detected'}\n")

    pip_pkgs, sys_cmds = [], []

    first = path.read_text(errors="replace").splitlines()[:1]
    is_py = path.suffix == ".py" or (first and "python" in first[0])

    if is_py:
        third, missing_py, cmds = scan_python(path)
        print("Third-party Python imports:", ", ".join(third) or "none")
        print("  Not installed:", ", ".join(missing_py) or "none")
        pip_pkgs = [PIP_NAMES.get(m, m) for m in missing_py]
        sys_cmds = [c for c in cmds if shutil.which(c) is None]
        print("External programs referenced:", ", ".join(cmds) or "none")
        print("  Missing:", ", ".join(sys_cmds) or "none")
    else:
        found, sys_cmds = scan_shell(path)
        print("Commands used:", ", ".join(found) or "none")
        print("  Missing:", ", ".join(sys_cmds) or "none")

    sys_pkgs = sorted({pkg_for(c, pm) for c in sys_cmds}) if pm else []

    print("\nPlan:")
    if sys_pkgs:
        print(f"  system packages ({pm}): {' '.join(sys_pkgs)}")
    if pip_pkgs:
        print(f"  pip packages (into .venv): {' '.join(pip_pkgs)}")
    if not sys_pkgs and not pip_pkgs:
        print("  nothing to install (or nothing detected).")
        return
    print("\nNote: names are guesses; a wrong guess just fails to install.")

    if not args.install:
        print("Dry run. Re-run with --install to proceed.")
        return
    if not args.yes and input("\nProceed? [y/N] ").lower() != "y":
        return

    if sys_pkgs:
        print("\nInstalling system packages...")
        if not run(install_cmd(pm, sys_pkgs)):
            print("  Bulk install failed; retrying one at a time.")
            for p in sys_pkgs:
                run(install_cmd(pm, [p]))
    if pip_pkgs:
        venv = path.parent / ".venv"
        print(f"\nInstalling pip packages into {venv} ...")
        if not venv.exists():
            run([sys.executable, "-m", "venv", str(venv)])
        py = venv / "bin" / "python"
        for p in pip_pkgs:
            run([str(py), "-m", "pip", "install", p])
        print(f"\nRun your script with: {py} {path.name}")

if __name__ == "__main__":
    main()
