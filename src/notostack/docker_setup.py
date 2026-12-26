"""The question of `notostack install` whether the gateway goes into Docker, and the installation of Docker for it.

Docker comes from the system's own package manager. Its commands are shown and need a yes of their own, because they
change the whole computer, not only notostack.
"""

import getpass
import shlex
import shutil
import subprocess
import sys
from collections.abc import Callable, Sequence
from pathlib import Path

from notostack import gateway_docker
from notostack.consent import is_accepted_answer
from notostack.gateway import DOCKER_SETTING
from notostack.settings import read, save

QUESTION = ("Run the gateway in Docker? Then it has no access to your files, but takes about 1 GB. "
            "Without Docker it runs directly on this computer. [y/N] ")
NEEDED = "On Windows the gateway to local and free models runs only in Docker. Use it? Nobody has tested this on Windows yet. [y/N] "
DESKTOP_NOTE = "Docker Desktop is free for persons and small companies; larger ones need a paid plan (https://docs.docker.com/subscription/desktop-license/)."
GROUP_NOTE = "The last command lets your user control Docker, which is as powerful as administrator rights."
LATER = "`notostack settings gateway-docker on`, or the page, moves the gateway into Docker later"


def install_commands(platform: str = sys.platform, which: Callable[[str], str | None] = shutil.which) -> tuple[list[list[str]], str]:
    """The commands that install Docker here, and what the user should know about them. Empty when there is no known way."""
    if platform == "win32":
        return ([["winget", "install", "--exact", "--id", "Docker.DockerDesktop"]] if which("winget") else []), DESKTOP_NOTE
    if platform == "darwin":
        return ([["brew", "install", "--cask", "docker-desktop"]] if which("brew") else []), DESKTOP_NOTE
    packages = next((command for name, command in (
        ("apt-get", ["apt-get", "install", "docker.io", "docker-compose-v2"]),
        ("dnf", ["dnf", "install", "moby-engine", "docker-compose"]),
        ("pacman", ["pacman", "-S", "--needed", "docker", "docker-compose"]),
    ) if which(name)), None)
    if packages is None or not which("systemctl"):
        return [], GROUP_NOTE
    return [["sudo", *packages], ["sudo", "systemctl", "enable", "--now", "docker"],
            ["sudo", "usermod", "-aG", "docker", getpass.getuser()]], GROUP_NOTE


def _run(command: Sequence[str]) -> bool:
    """With the terminal, because the package manager and sudo ask there."""
    try:
        return subprocess.run(list(command)).returncode == 0
    except OSError:
        return False


def _install(ask: Callable[[str], str], run: Callable[[Sequence[str]], bool]) -> None:
    commands, note = install_commands()
    if not commands:
        print("Docker is not installed. How to get it: https://docs.docker.com/get-started/get-docker/")
        return
    print("\nDocker is not installed. These commands install it on this computer:")
    print("".join(f"  {shlex.join(command)}\n" for command in commands) + note)
    if not is_accepted_answer(ask("Run them now? [y/N] ")):
        return
    for command in commands:
        if not run(command):
            print(f"this failed: {shlex.join(command)}")
            return


def offer(home: Path, ask: Callable[[str], str], is_needed: bool, run: Callable[[Sequence[str]], bool] = _run) -> None:
    """Ask, install Docker when it is missing, and save the setting only when Docker can be used now. ``is_needed``: the
    gateway does not run here without it."""
    if read(home)[DOCKER_SETTING] or not is_accepted_answer(ask(NEEDED if is_needed else QUESTION)):
        return
    if shutil.which("docker") is None:
        _install(ask, run)
    problem = gateway_docker.problem()
    if problem:
        print(f"{problem}. {'The gateway is left out' if is_needed else 'The gateway goes on this computer directly'} for now; {LATER}.")
        return
    save(home, {DOCKER_SETTING: True})
