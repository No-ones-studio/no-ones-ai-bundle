from pathlib import Path
import shutil
import subprocess
import sys
import venv

SOURCE = Path(__file__).resolve().parent / "servers"

NAMES = [
    "project-graph-mcp",
    "project-knowledge-mcp",
    "project-context-mcp",
    "context-optimizer-mcp",
    "benchmark-mcp",
    "error-diagnostics-mcp",
    "dataset-mcp",
]


def run(args):
    subprocess.run(args, check=True)


def main():
    target = Path(sys.argv[1]).expanduser().resolve()
    servers = target / "servers"
    env = target / ".venv"

    target.mkdir(parents=True, exist_ok=True)

    for name in NAMES:
        source = SOURCE / name
        destination = servers / name
        if not source.is_dir():
            raise SystemExit(f"Missing server source: {name}")
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copytree(
            source,
            destination,
            dirs_exist_ok=True,
            ignore=shutil.ignore_patterns(
                "__pycache__", ".venv", "*.pyc", "*.db",
                "*.db-wal", "*.db-shm", "*.sqlite", "*.sqlite3",
                ".env", "logs",
            ),
        )

    if not env.exists():
        venv.EnvBuilder(with_pip=True).create(env)

    python = env / ("Scripts/python.exe" if sys.platform == "win32" else "bin/python")

    requirements = [servers / name / "requirements.txt" for name in NAMES]
    packages = sorted({
        line.strip()
        for file in requirements
        for line in file.read_text(encoding="utf-8").splitlines()
        if line.strip() and not line.lstrip().startswith("#")
    })

    packages.extend(["tomlkit==0.15.3", "ruamel.yaml==0.19.1"])
    packages = sorted(set(packages))
    run([str(python), "-m", "pip", "install", *packages])
    print(f"Developer Toolkit installed at: {target}")


if __name__ == "__main__":
    if len(sys.argv) != 2:
        raise SystemExit("Usage: install.py TARGET_DIRECTORY")
    main()
