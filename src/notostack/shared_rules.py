"""The shared rules: a template in the repo, rendered as a copy into each chosen agent's global instructions.

Claude Code gets ``data/shared_rules.md`` and the other agents ``data/agent_rules.md`` (or the file of the
same name in notostack's home). Both are filled from rules.json and the catalog, so the advice and the
routing data cannot drift. Each copy is a marked block, tracked in the manifest's ``blocks`` list and
removed exactly on uninstall. Copies, not symlinks, until after V1.
"""

from collections.abc import Mapping, Sequence
from dataclasses import replace
from pathlib import Path
from string import Template

from notostack.agents import AGENTS, CLAUDE_CODE, HERMES, Agent, missing_message
from notostack.catalog import (
    TASK_TYPES, TIERS, Model, Rule, load_models, load_rules, load_subagents, read_data,
)
from notostack.manifest import Manifest, OwnedBlock, update_manifest
from notostack.markers import HTML_STYLE, block_style, remove_block, upsert_block
from notostack.router import served_tier
from notostack.textfile import apply_to_file, write_user_file

TEMPLATE_FILENAME = "shared_rules.md"
AGENT_TEMPLATE_FILENAME = "agent_rules.md"
BLOCK_ID = "routing"
COOPERATION_BLOCK_ID = "cooperation"  # how Claude Code and Hermes hand work to each other
COOPERATION_TEMPLATES = {CLAUDE_CODE: "cooperation_claude.md", HERMES: "cooperation_hermes.md"}
CAVEMAN_BLOCK_ID = "caveman"  # Hermes has no start hook that would load the skill
HELPERS_BLOCK_ID = "helpers"  # which work Hermes gives to subagents on its own, on a smaller model
BLOCK_TEMPLATES = {COOPERATION_BLOCK_ID: COOPERATION_TEMPLATES, CAVEMAN_BLOCK_ID: {HERMES: "caveman_hermes.md"},
                   HELPERS_BLOCK_ID: {HERMES: "helpers_hermes.md"}}
CHEAP_TIERS = ("local", "free")
NO_MODEL = "no model"  # shown for a rule no tier at or above its minimum can serve; names no tier


class SharedRulesError(Exception):
    pass


def _sizes(rules: list[Rule], models: Sequence[Model]) -> str:
    """One clause per size band, naming the tier the router starts from for it (see router.served_tier).

    A band that the next band shares its tier with adds nothing, so it is left out.
    """
    tiers = [served_tier(rule.min_tier, models) or NO_MODEL for rule in rules]
    parts = []
    for index, rule in enumerate(rules):
        if index + 1 < len(rules) and tiers[index + 1] == tiers[index]:
            continue
        if rule.max_size_tokens is not None:
            parts.append(f"up to {rule.max_size_tokens} tokens {tiers[index]}")
        else:
            parts.append(f"{'larger' if parts else 'any size'} {tiers[index]}")
    return ", ".join(parts)


def _run_advice(models: Sequence[Model]) -> str:
    """Suggest `notostack run` only when the catalog has a model that is not Claude."""
    found = {model.tier for model in models}
    cheap = [tier for tier in CHEAP_TIERS if tier in found]
    if not cheap:
        return ""
    # Only the cheap tiers the catalog has are named. The top one covers the lower ones, since a task whose
    # minimum is local can climb to a free model.
    limit = " Free models are used only in projects the user has listed." if "free" in cheap else ""
    return (f"For a task whose minimum tier is {cheap[-1]} or lower, `notostack run --task-type TYPE PROMPT`\n"
            f"sends it to a {' or '.join(cheap)} model instead of Claude.{limit}")


def _cheap_size(rules: list[Rule], models: Sequence[Model]) -> str | None:
    """The sizes of a task type that start at a local or free model, or None when none does."""
    cheap = [rule for rule in rules if served_tier(rule.min_tier, models) in CHEAP_TIERS]
    if not cheap:
        return None
    largest = cheap[-1].max_size_tokens  # rules are in size order, and a larger task never has a lower tier
    return "any size" if largest is None else f"up to {largest} tokens"


def _agent_run_advice(rules: Sequence[Rule], models: Sequence[Model]) -> str:
    """`notostack run` for an agent that is not Claude: which tasks a local or free model takes, with no tiers."""
    sizes = {t: _cheap_size([r for r in rules if r.task_type == t], models) for t in TASK_TYPES}
    lines = [f"- {task}: {size}" for task, size in sizes.items() if size]
    if not lines:
        return ""
    served = {model.tier for model in models}
    cheap = " or ".join(tier for tier in CHEAP_TIERS if tier in served)
    notes = [] if served <= set(CHEAP_TIERS) else [
        "When no such model can take it, the command uses a Claude model through the user's Claude Code login."]
    notes += ["Free models are used only in projects the user has listed."] if "free" in served else []
    return "\n".join([
        "", "", "For a task whose prompt holds everything it needs, `notostack run --task-type TYPE PROMPT` sends it to a",
        f"{cheap} model and prints the answer. Task types and sizes (about 4 characters per token):", "", *lines,
        *(["", *notes] if notes else []),
    ])


def _fill(home: Path, filename: str, values: Mapping[str, str]) -> str:
    text, source = read_data(home, filename)
    try:
        return Template(text).substitute(values).rstrip("\n")
    except (KeyError, ValueError) as exc:
        raise SharedRulesError(f"{source}: unknown or malformed placeholder: {exc}") from None


def render(home: Path, agent: str = CLAUDE_CODE) -> str:
    """The rules text for one agent: its template filled from rules.json and the catalog.

    Only tiers that have a model in the catalog are named; a rule's tier is the one the router would start from.
    """
    models = load_models(home)
    rules = load_rules(home, lambda _: None)
    if agent != CLAUDE_CODE:
        return _fill(home, AGENT_TEMPLATE_FILENAME, {"agent": agent, "run_advice": _agent_run_advice(rules, models)})
    named = [f"{name}: {task}" for name, task in load_subagents(home).items()]
    served = {model.tier for model in models}
    return _fill(home, TEMPLATE_FILENAME, {
        "tiers": ", ".join(tier for tier in TIERS if tier in served),
        "task_rules": "\n".join(f"- {t}: {_sizes([r for r in rules if r.task_type == t], models)}" for t in TASK_TYPES),
        "subagents": "; ".join([*named, "any other: keeps the model it has"]),
        "run_advice": _run_advice(models),
    })


def _body(home: Path, agent: str, block_id: str) -> str:
    return _fill(home, BLOCK_TEMPLATES[block_id][agent], {}) if block_id in BLOCK_TEMPLATES else render(home, agent)


def _install_block(path: Path, block_id: str, body: str, recorded: Sequence[OwnedBlock]) -> OwnedBlock:
    created = not path.exists() or any(block.path == str(path) and block.created_file for block in recorded)
    apply_to_file(path, lambda text: upsert_block(text, block_id, body, HTML_STYLE))
    return OwnedBlock(path=str(path), block_id=block_id, created_file=created)


def plan_removal(block: OwnedBlock) -> tuple[str, str | None]:
    """The file's text before and after uninstall (None: the file goes)."""
    original = Path(block.path).read_bytes().decode("utf-8")
    updated = remove_block(original, block.block_id, block_style(Path(block.path)))
    return original, None if block.created_file and not updated else updated


def remove_owned(block: OwnedBlock) -> None:
    """Take a block out of its file, and the file away when notostack created it and nothing else is in it."""
    path = Path(block.path)
    if not path.exists():
        return
    original, updated = plan_removal(block)
    if updated is None:
        path.unlink()
    elif updated != original:
        write_user_file(path, updated)


def _same_file(path: Path, others: Sequence[Path]) -> Path | None:
    return next((other for other in others if other != path and other.resolve() == path.resolve()), None)


def plan(
    home: Path, agent: Agent, root: Path, others: Sequence[Path] = (), block_id: str = BLOCK_ID,
) -> tuple[Path, str, str]:
    """The agent's instructions file, with its text before and after install. Raises instead of doing harm.

    ``others`` are instructions files that hold (or will hold) a block for another agent.
    """
    if not root.is_dir():
        raise SharedRulesError(missing_message(agent, root))
    path = root / agent.rules_file
    shared = _same_file(path, others)
    if shared:
        raise SharedRulesError(f"{path} and {shared} are the same file, and it can hold the notes of one agent only; "
                               "name that agent with --agent, or uninstall first to change it")
    before = path.read_bytes().decode("utf-8") if path.exists() else ""
    own = before
    for known in (BLOCK_ID, *BLOCK_TEMPLATES):
        own = remove_block(own, known, HTML_STYLE)
    if agent.name == HERMES and not own.strip():
        raise SharedRulesError(f"{path} is missing or empty. It holds Hermes's identity, which notostack's notes would "
                               f"replace; start `{agent.command}` once to create it, then run `notostack install` again")
    return path, before, upsert_block(before, block_id, _body(home, agent.name, block_id), HTML_STYLE)


def recorded_paths(manifest: Manifest, block_id: str = BLOCK_ID) -> tuple[Path, ...]:
    return tuple(Path(block.path) for block in manifest.blocks if block.block_id == block_id)


def install(home: Path, roots: Mapping[str, Path], block_id: str = BLOCK_ID) -> None:
    """Write (or refresh) the rendered copy for every named agent. Idempotent."""

    def change(manifest: Manifest) -> Manifest:
        planned: dict[str, Path] = {}
        for name, root in roots.items():  # validate every file before writing any
            planned[name], _, _ = plan(
                home, AGENTS[name], root, (*recorded_paths(manifest, block_id), *planned.values()), block_id)
        blocks = list(manifest.blocks)
        for name, path in planned.items():
            block = _install_block(path, block_id, _body(home, name, block_id), blocks)
            blocks = [b for b in blocks if (b.path, b.block_id) != (str(path), block_id)] + [block]
        return replace(manifest, blocks=tuple(blocks))

    update_manifest(home, change)


def uninstall(home: Path) -> None:
    """Remove every recorded block. A file notostack created is deleted once it is empty."""

    def change(manifest: Manifest) -> Manifest:
        for block in manifest.blocks:
            remove_owned(block)
        return replace(manifest, blocks=())

    update_manifest(home, change)
