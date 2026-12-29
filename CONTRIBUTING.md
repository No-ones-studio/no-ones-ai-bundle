# Contributing

## What you can work on

[docs/PLANS.md](docs/PLANS.md) lists what we would like to add, and what is only a suggestion so far. Open an issue before you start on something large.

## Tests

```
uv run python -m unittest discover -s tests
```

The suite uses the standard library `unittest` only.

The server of `notostack observe` needs FastAPI, so its tests are skipped above. CI runs them with the locked libraries:

```
uv run --with-requirements src/notostack/data/observer/lock.txt python -m unittest discover -s tests -p test_observer.py
```

The servers of the `developer-toolkit` add-on need its packages, so their tests are skipped too. CI runs them with:

```
uv run --with-requirements src/notostack/data/addons/developer-toolkit/servers/lock.txt python -m unittest discover -s tests -p test_developer_toolkit.py
```

The `handoff-move` plugin has its own tests, which need Claude Code (no login, no model call) and do not run in CI:

```
claude plugin test src/notostack/data/handoff/handoff-move
```

## Coverage

`coverage` is not a project dependency. Run it ephemerally:

```
uv run --with coverage coverage run --source=src/notostack -m unittest discover -s tests
uv run --with coverage coverage report -m
```

The target is 80% overall and per new file.

## CI

`.github/workflows/ci.yml` runs on push, pull request and manual dispatch:

- `test`: ubuntu-latest, windows-latest and macos-latest, each on Python 3.10, 3.12 and 3.14.
- `wheel`: builds the wheel on ubuntu-latest and checks the package data.
- `install`: a real install, reinstall and uninstall round trip on ubuntu, macos and Windows (PowerShell 5.1 and pwsh).

`macos-again.yml` starts jobs again that GitHub cancelled because no runner was free, on `main` and on release tags, up to 12 times. It never restarts a test that failed.

## Third-party notices

`THIRD_PARTY_NOTICES.md` is generated. After changing a pin, run `python scripts/third_party_notices.py --fetch` (it asks PyPI for the new licences), check them, and commit both files. A test fails otherwise.

## Your own agents, workflows, skills and plugins

These need no code: write an add-on, one JSON file ([docs/ADDONS.md](docs/ADDONS.md)), and open a pull request with it in `src/notostack/data/addons/`, or keep it in a repository of your own.

## Rules

- No new dependencies and no network in core logic.
- Everything must work on Windows, macOS and Linux.
- Pin versions exactly.
