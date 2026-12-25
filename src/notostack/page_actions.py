"""What the settings page does besides the settings: API keys, which projects may use free models, and add-ons. It uses the
same functions as the terminal commands. Raises ValueError for a request that is wrong, before anything is changed.

Where the terminal asks a question, the page must send back what it showed: who gets the prompts, or the lines of the plan.
So nobody agrees to something other than what is done, and an agent cannot say yes by mistake.
"""

from collections.abc import Collection, Mapping, Sequence
from dataclasses import replace
from importlib.util import find_spec
from pathlib import Path
from typing import TYPE_CHECKING, Any

from notostack import addons, addons_cli, free_tier, gateway
from notostack.consent import has_consent
from notostack.free_cli import receivers
from notostack.free_providers import FreeProvider, load_free_providers
from notostack.gateway_resume import bring_up
from notostack.keys_cli import add_model, test_models
from notostack.manifest import read_manifest
from notostack.project import read_projects
from notostack.secretstore import delete_secret, set_secret

if TYPE_CHECKING:
    from notostack.cli import Context

MAX_KEY = 1000
NO_KEYRING = ("Storing a key needs one more package. The install script of notostack adds it: "
              "`sh install.sh`, on Windows `install.ps1`.")
CHANGED = "this changed in the meantime, so nothing was done; look at it again"


# ---- API keys ----

def _provider(home: Path, name: str) -> FreeProvider:
    found = next((provider for provider in load_free_providers(home) if provider.secret == name), None)
    if found is None:
        raise ValueError(f"there is no provider {name!r}")
    return found


def keys_view(home: Path) -> list[dict[str, Any]]:
    stored = {entry.name for entry in read_manifest(home).secrets}
    return [{"name": p.secret, "label": p.label, "url": p.key_url, "limits": p.limits_note, "data": p.data_note,
             "models": [model["id"] for model in p.models], "is_stored": p.secret in stored} for p in load_free_providers(home)]


def other_keys(home: Path) -> list[str]:
    """Stored keys that belong to none of the providers, such as one for a model in the user's own models.json."""
    known = {provider.secret for provider in load_free_providers(home)}
    return [entry.name for entry in read_manifest(home).secrets if entry.name not in known]


def keys_problem() -> str | None:
    return None if find_spec("keyring") else NO_KEYRING


def _use_keys(ctx: "Context") -> list[str]:
    """A running gateway holds the keys it was started with, so it starts again."""
    from notostack.setup_cli import refresh_agent_models  # imported here: it is slow to load

    done = refresh_agent_models(ctx)
    if gateway.is_usable(ctx.home()):
        was_running = gateway.stop(ctx.home())
        started = bring_up(ctx.home(), ctx.secret_store)
        done += [started] if started else ["stopped the gateway: it has no models left"] if was_running else []
    return done


def store_key(ctx: "Context", name: str, value: str) -> list[str]:
    provider, value = _provider(ctx.home(), name), value.strip()
    if not value or len(value) > MAX_KEY or not value.isascii() or not value.isprintable() or " " in value:
        raise ValueError("this does not look like a key: it must be one word, without spaces")
    set_secret(ctx.secret_store(ctx.home()), provider.secret, value)
    for model in provider.models:
        add_model(ctx.home(), model)
    return _use_keys(ctx)


def remove_key(ctx: "Context", name: str) -> list[str]:
    delete_secret(ctx.secret_store(ctx.home()), name if name in other_keys(ctx.home()) else _provider(ctx.home(), name).secret)
    return _use_keys(ctx)


def test_key(ctx: "Context", name: str) -> list[dict[str, Any]]:
    """One short request to each model of the provider, through the gateway."""
    home = ctx.home()
    provider = _provider(home, name)
    if not gateway.is_usable(home):
        raise ValueError("the test needs the gateway; `notostack install` sets it up")
    if not gateway.status(home).healthy:
        raise ValueError("the gateway does not run; `notostack gateway start` starts it")
    return [{"model": model, "problem": problem}
            for model, problem, _ in test_models(ctx, home, [model["id"] for model in provider.models])]


# ---- projects: may free models be used there ----

def _folder(text: str) -> Path:
    path = Path(text.strip()).expanduser()
    if not text.strip() or not path.is_absolute():
        raise ValueError("type the whole path of the folder, from its start")
    return path


def _project(text: str) -> Path:
    path = _folder(text)
    if not path.is_dir():
        raise ValueError(f"there is no folder {path}")
    root = free_tier.project_root(path)
    if free_tier.is_too_wide(root):
        raise ValueError(f"{root} holds more than one project; choose the folder of the project itself")
    return root


def projects_view(home: Path, seen: Collection[str] = ()) -> dict[str, Any]:
    """``seen``: folders where agents worked lately. Free models are off in a project until the user says yes."""
    answers, added = free_tier.answers(home), read_projects(home)
    recent = {free_tier.project_root(path) for path in map(Path, seen) if path.is_absolute() and path.is_dir()}
    known = {path for path in recent if not free_tier.is_too_wide(path)} | set(answers) | {Path(name) for name in added}
    return {
        "receivers": receivers(home),
        "projects": [{
            "path": str(path), "exists": path.is_dir(), "answer": answers.get(path),
            "allowed": free_tier.is_allowed(home, path, lambda _: None),
            "check": added[str(path)].check if str(path) in added else None,
        } for path in sorted(known)],
    }


def answer_project(home: Path, folder: str, answer: bool | None, shown: Sequence[str]) -> None:
    """``shown``: who gets the prompts, as the page named them with the question. None forgets the answer."""
    if answer is None:
        free_tier.forget(home, _folder(folder))
        return
    root = _project(folder)
    if answer and list(shown) != receivers(home):
        raise ValueError(CHANGED)
    free_tier.answer(home, root, answer)


# ---- add-ons ----

def _addon(ctx: "Context", name: str, folder: str | None) -> tuple[addons.Status, addons.Env]:
    known, _ = addons.load(ctx.home())
    if name not in known:
        raise ValueError(f"there is no add-on {name!r}")
    env = addons.in_project(addons_cli.environment(ctx), _project(folder) if folder else None)
    return addons.status(known[name], env), env


def _license(home: Path, found: addons.Status) -> dict[str, str] | None:
    """The license that still has to be accepted."""
    spec = found.addon.spec
    if spec is None or has_consent(read_manifest(home), spec.tool, spec.pinned_version):
        return None
    return {"tool": f"{spec.tool} {spec.pinned_version}", "license": spec.license, "url": spec.license_url}


def addons_view(ctx: "Context", folders: Collection[str]) -> dict[str, Any]:
    """An add-on that is set up per repository has its state in each of the folders that is one."""
    found, broken = addons.load(ctx.home())
    everywhere = replace(addons_cli.environment(ctx), project=None)
    inside = [addons.in_project(everywhere, Path(folder)) for folder in folders if Path(folder).is_dir()]
    listed = []
    for addon in found.values():
        is_per_project = addon.scope == addons.PROJECT
        places = []
        for env in [env for env in inside if env.project] if is_per_project else [everywhere]:
            status = addons.status(addon, env)
            places.append({"project": str(env.project) if is_per_project else None, "state": status.state,
                           "note": status.note, "actions": status.actions})
        listed.append({"name": addon.name, "title": addon.title, "about": addon.about, "is_own": not addon.is_shipped,
                       "per_project": is_per_project, "places": places})
    return {"addons": listed, "warnings": broken}


def plan_addon(ctx: "Context", name: str, action: str, folder: str | None) -> dict[str, Any]:
    found, env = _addon(ctx, name, folder)
    if action not in found.actions:
        raise ValueError(f"{name}: nothing to do, it is {found.state}{f' ({found.note})' if found.note else ''}")
    return {"lines": addons_cli.plan(found, action, env), "license": _license(ctx.home(), found) if action == "on" else None}


def change_addon(ctx: "Context", name: str, action: str, folder: str | None, shown: Mapping[str, Any]) -> list[str]:
    """``shown``: the answer of ``plan_addon`` that the user said yes to, its license included."""
    if dict(shown) != plan_addon(ctx, name, action, folder):
        raise ValueError(CHANGED)
    found, env = _addon(ctx, name, folder)
    addons_cli.do(ctx, found, action, env, frozenset({name}) if shown["license"] else frozenset(), is_asked=False)
    return [f"{name}: {'on; restart open agent sessions to load it' if action == 'on' else 'removed' if action == 'remove' else 'off'}"]
