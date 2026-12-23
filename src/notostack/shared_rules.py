"""The shared rules file: one template in the repo, rendered as a copy into each target.

The template (``data/shared_rules.md``, or ``<home>/shared_rules.md``) is filled from rules.json,
so the advice and the routing data cannot drift. Each target gets a marked block, tracked in the
manifest's ``blocks`` list and removed exactly on uninstall. Copies, not symlinks, until after V1.
"""

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from pathlib import Path
from string import Template

from notostack.catalog import (
    TASK_TYPES, TIERS, Model, Rule, load_models, load_rules, load_subagents, read_data,
)
from notostack.claude_hooks import claude_dir
from notostack.manifest import Manifest, OwnedBlock, update_manifest
from notostack.markers import HTML_STYLE, remove_block, upsert_block
from notostack.router import served_tier
from notostack.textfile import apply_to_file, write_user_file

TEMPLATE_FILENAME = "shared_rules.md"
NO_MODEL = "no model"  # shown for a rule no tier at or above its minimum can serve; names no tier


class SharedRulesError(Exception):
    pass


@dataclass(frozen=True)
class Target:
    root: Callable[[], Path]  # the directory that must already exist
    filename: str
    block_id: str


# Only targets SOT lists. A new target (after V1: AGENTS.md for Codex) is one more entry.
TARGETS: dict[str, Target] = {
    "claude-code": Target(root=claude_dir, filename="CLAUDE.md", block_id="routing"),
}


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
    cheap = [tier for tier in ("local", "free") if tier in found]
    if not cheap:
        return ""
    # Only the cheap tiers the catalog has are named. The top one covers the lower ones, since a task whose
    # minimum is local can climb to a free model.
    limit = " Free models are used only in projects the user has listed." if "free" in cheap else ""
    return (f"For a task whose minimum tier is {cheap[-1]} or lower, `notostack run --task-type TYPE PROMPT`\n"
            f"sends it to a {' or '.join(cheap)} model instead of Claude.{limit}")


def render(home: Path) -> str:
    """The shared rules text: the template filled from rules.json and the catalog.

    Only tiers that have a model in the catalog are named; a rule's tier is the one the router would start from.
    """
    models = load_models(home)
    rules, subagents = load_rules(home, lambda _: None), load_subagents(home)
    named = [f"{name}: {task}" for name, task in subagents.items()]
    served = {model.tier for model in models}
    text, source = read_data(home, TEMPLATE_FILENAME)
    try:
        return Template(text).substitute(
            tiers=", ".join(tier for tier in TIERS if tier in served),
            task_rules="\n".join(
                f"- {t}: {_sizes([r for r in rules if r.task_type == t], models)}" for t in TASK_TYPES
            ),
            subagents="; ".join([*named, "any other: keeps the model it has"]),
            run_advice=_run_advice(models),
        ).rstrip("\n")
    except (KeyError, ValueError) as exc:
        raise SharedRulesError(f"{source}: unknown or malformed placeholder: {exc}") from None


def _install_block(path: Path, block_id: str, body: str, previous: OwnedBlock | None) -> OwnedBlock:
    created = not path.exists() or (previous is not None and previous.created_file)
    apply_to_file(path, lambda text: upsert_block(text, block_id, body, HTML_STYLE))
    return OwnedBlock(path=str(path), block_id=block_id, created_file=created)


def plan_removal(block: OwnedBlock) -> tuple[str, str | None]:
    """The file's text before and after uninstall (None: the file goes)."""
    original = Path(block.path).read_bytes().decode("utf-8")
    updated = remove_block(original, block.block_id, HTML_STYLE)
    return original, None if block.created_file and not updated else updated


def _uninstall_block(block: OwnedBlock) -> None:
    path = Path(block.path)
    if not path.exists():
        return
    original, updated = plan_removal(block)
    if updated is None:
        path.unlink()
    elif updated != original:
        write_user_file(path, updated)


def install(home: Path, roots: Mapping[str, Path] | None = None) -> None:
    """Write (or refresh) the rendered copy into every target. Idempotent."""
    body = render(home)
    paths = {}
    for name, target in TARGETS.items():
        root = (roots or {}).get(name) or target.root()
        if not root.is_dir():
            raise SharedRulesError(f"{root} not found: is the {name} target installed?")
        paths[name] = root / target.filename

    def change(manifest: Manifest) -> Manifest:
        for name, path in paths.items():  # validate every target before writing any
            current = path.read_bytes().decode("utf-8") if path.exists() else ""
            upsert_block(current, TARGETS[name].block_id, body, HTML_STYLE)
        blocks = list(manifest.blocks)
        for name, path in paths.items():
            key = (str(path), TARGETS[name].block_id)
            previous = next((b for b in blocks if (b.path, b.block_id) == key), None)
            blocks = [b for b in blocks if b is not previous]
            blocks.append(_install_block(path, TARGETS[name].block_id, body, previous))
        return replace(manifest, blocks=tuple(blocks))

    update_manifest(home, change)


def uninstall(home: Path) -> None:
    """Remove every recorded block. A file notostack created is deleted once it is empty."""

    def change(manifest: Manifest) -> Manifest:
        for block in manifest.blocks:
            _uninstall_block(block)
        return replace(manifest, blocks=())

    update_manifest(home, change)
