import argparse
import json
import math
import sys
import time
from collections.abc import Callable
from functools import cache
from pathlib import Path

from notostack.catalog import CatalogError, load_models
from notostack.gateway import PROFILES, GatewayError, model_health, start, status, stop
from notostack.gateway_resume import choose_options, mark_stopped
from notostack.manifest import ManifestError
from notostack.secretstore import SecretsError, SecretStore, get_secret
from notostack.settings import SettingsError

FAILURE_EXIT_CODE = 1


def add_parsers(subcommands: "argparse._SubParsersAction[argparse.ArgumentParser]") -> None:
    parser = subcommands.add_parser("gateway", help="start, stop or check the local LiteLLM gateway")
    actions = parser.add_subparsers(dest="gateway_command", required=True)
    starter = actions.add_parser("start", help="write the config and start the gateway on 127.0.0.1")
    starter.add_argument(
        "--profile", choices=PROFILES,
        help="local models: laptop (Ollama) or pc (llama-swap) (default: as at the last start, else the one that answers)"
    )
    starter.add_argument(
        "--local-port", type=int, metavar="PORT",
        help="where Ollama or llama-swap listens on 127.0.0.1 (default: 11434 for laptop, 8080 for pc)",
    )
    actions.add_parser("stop", help="stop the gateway and its whole process group; it stays stopped until `start`")
    checker = actions.add_parser("status", help="exit 0 when running and healthy, 1 otherwise")
    checker.add_argument("--json", action="store_true", help="print machine-readable output")


def run(args: argparse.Namespace, home: Path, open_store: Callable[[Path], SecretStore]) -> int:
    try:
        if args.gateway_command == "status":
            state = status(home)
            if args.json:
                print(json.dumps(
                    {"running": state.running, "healthy": state.healthy, "pid": state.pid, "port": state.port}
                ))
            elif state.running:
                print(f"running on 127.0.0.1:{state.port} ({state.where}), healthy: {state.healthy}")
                for name, health in model_health(home).items():
                    left = math.ceil((health.retry_at - time.time()) / 60)
                    print(f"  {name}: {health.served} answers" + (
                        f"; failed ({health.error}), next try in {left} min" if left > 0 else ""))
            else:
                print("not running")
            return 0 if state.running and state.healthy else FAILURE_EXIT_CODE
        if args.gateway_command == "stop":
            is_stopped = stop(home)
            mark_stopped(home, True)
            print("stopped" if is_stopped else "not running")
            return 0
        store = cache(lambda: open_store(home))  # opened only when a model needs an API key
        profile, local_port = choose_options(home, args.profile, args.local_port)
        catalog = load_models(home)
        others = sorted({model.local_port for model in catalog if model.local_port} - {local_port})
        if args.local_port is not None and others:
            print(f"note: models that `notostack models --check` found on port {', '.join(map(str, others))} stay there. If that program "
                  "has moved, run the check again", file=sys.stderr)
        state, rendered = start(
            home, catalog, profile, lambda name: get_secret(store(), name), local_port=local_port
        )
        mark_stopped(home, False)
        for reason in rendered.skipped:
            print(f"warning: skipped {reason}", file=sys.stderr)
        print(f"gateway running on 127.0.0.1:{state.port} ({state.where}), profile {profile}, "
              f"{len(rendered.config['model_list'])} models")
        return 0
    except (GatewayError, CatalogError, SecretsError, ManifestError, SettingsError, OSError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return FAILURE_EXIT_CODE
