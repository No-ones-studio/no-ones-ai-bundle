"""Print the gateway key for an agent: `python -I -m notostack.gateway_key --home <home>`.

Codex CLI and Hermes run this at each start, in the project they work in, because the gateway makes new keys
every time it starts. In a project listed for free models it prints the master key, elsewhere the local key,
which opens only the local models (gateway_launcher.Guard). A gateway that does not run is started first.
"""

import os
import sys
from pathlib import Path

from notostack.catalog import CatalogError
from notostack.free_tier import current_project, is_allowed
from notostack.gateway import HOST, KEY_FILENAME, LOCAL_KEY_FILENAME, GatewayError, key_for
from notostack.gateway_resume import resume
from notostack.ledger import warn_stderr
from notostack.manifest import ManifestError
from notostack.secretstore import SecretsError
from notostack.settings import SettingsError

MODULE = "notostack.gateway_key"
HOME_FLAG = "--home"
# Set by `notostack delegate`, whose agent works in a copy: the project the copy was made from.
PROJECT_ENV = "NOTOSTACK_PROJECT"
# Set there too for a run in a sandbox, where this module and the key files cannot be reached.
SANDBOX_KEY_ENV = "NOTOSTACK_SANDBOX_KEY"


def agent_key(home: Path, project: Path | None) -> str:
    """Raises GatewayError when the gateway does not run and was not to be started."""
    name = KEY_FILENAME if is_allowed(home, project, warn_stderr) else LOCAL_KEY_FILENAME
    key, is_still_ours = key_for(home, HOST, resume(home).port, name)
    if not is_still_ours():
        raise GatewayError("the gateway stopped while its key was read")
    return key


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    if len(args) != 2 or args[0] != HOME_FLAG:
        print(f"usage: python -I -m {MODULE} {HOME_FLAG} HOME", file=sys.stderr)
        return 2
    try:
        given = os.environ.get(PROJECT_ENV)
        print(agent_key(Path(args[1]), Path(given) if given else current_project()))
    except (GatewayError, CatalogError, SecretsError, ManifestError, SettingsError, OSError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
