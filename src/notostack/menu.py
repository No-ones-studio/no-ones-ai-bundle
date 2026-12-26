"""A numbered menu on the terminal: the only prompt that is not a yes or no question."""

from collections.abc import Callable, Sequence


def choose_one(ask: Callable[[str], str], title: str, options: Sequence[str], default: int) -> int:
    """The chosen position (from 0). Enter takes the default. EOFError passes through."""
    print(title)
    for number, option in enumerate(options, start=1):
        print(f"  {number}. {option}")
    while True:
        answer = ask(f"Number [{default + 1}]: ").strip()
        if not answer:
            return default
        if answer.isdecimal() and 1 <= int(answer) <= len(options):
            return int(answer) - 1
        print(f"please answer with a number from 1 to {len(options)}")


def choose(
    ask: Callable[[str], str], title: str, options: Sequence[str], default: Sequence[int],
) -> tuple[int, ...]:
    """The chosen positions (from 0), in menu order. Enter takes the default. EOFError passes through."""
    print(title)
    for number, option in enumerate(options, start=1):
        print(f"  {number}. {option}")
    usual = " ".join(str(index + 1) for index in default) or "none"
    while True:
        answer = ask(f"Numbers, separated by spaces [{usual}]: ").replace(",", " ").split()
        if not answer:
            return tuple(default)
        if all(word.isdecimal() and 1 <= int(word) <= len(options) for word in answer):
            return tuple(sorted({int(word) - 1 for word in answer}))
        print(f"please answer with numbers from 1 to {len(options)}")
