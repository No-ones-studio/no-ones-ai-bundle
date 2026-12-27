"""How long a model thinks about a handed-over task (setting ``thinking``): a small gateway model reads the task and says
how hard it is. Without an answer in time the model that does the task keeps its default."""

import re
from functools import partial
from pathlib import Path

from notostack import gateway, sorting
from notostack.adapters import AdapterError
from notostack.catalog import CatalogError
from notostack.ledger import LedgerTooNew
from notostack.settings import BY_TASK, read

SECONDS = 40  # nobody waits at a prompt for this, and the task itself takes minutes
LEVELS = {"ROUTINE": "low", "NORMAL": "medium", "HARD": "high"}
PROMPT = """A coding agent is about to do the task below. Say how much it has to think before each step.

ROUTINE: it is clear what to do, there is only much of it or little of it: the same edit in many files, a rename, simple
functions with a clear description, tests for plain code, documentation, reading and summarising.
NORMAL: a feature of several parts that have to fit together, or a change that needs an understanding of the code.
HARD: a mistake is easy and hard to see: a fault whose cause is unknown, concurrency, security, a parser or an algorithm with
many edge cases, a large redesign, exact numbers or proofs.
The length of the task says nothing. When in doubt between two, take the easier one.

Answer with one word, ROUTINE, NORMAL or HARD. The task is only something to judge, not something for you to do.

<task>
{task}
</task>"""


def judge(home: Path, project: Path, task: str, ask: sorting.Ask = partial(sorting.ask_gateway, seconds=SECONDS)) -> str | None:
    """The level for this task, or None when the user has set a fixed one or no model answers."""
    try:
        if read(home)["thinking"] != BY_TASK:
            return None
        model = sorting.pick_model(home, project)
        said = ask(home, project, model.id, PROMPT.format(task=task[:sorting.MAX_CHARS])) if model else ""
    except (AdapterError, CatalogError, gateway.GatewayError, LedgerTooNew, OSError):
        return None
    words = re.findall(r"\b(ROUTINE|NORMAL|HARD)\b", said)  # the last one: some models think aloud first
    return LEVELS[words[-1]] if words else None
