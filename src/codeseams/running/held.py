"""Run one command inside its limits, write down what it used, and stop it cleanly when a limit is reached."""

from __future__ import annotations

import argparse
import json
from collections.abc import Callable
from pathlib import Path
from typing import Any, TextIO

from codeseams.exits import ExitCode
from codeseams.model_rules import cost_cap, forecast, spend
from codeseams.model_rules.usage import Usage

CAP_STOP_FILES = {
    "split": " Your branch is as it was at the start.",
    "untangle": " Every file is as it was at the start.",
    "apply": " Every file is as it was at the start.",
}
MAX_TOKENS_HELP = ("Stop before any model call that could take this run over N tokens, in and out together. It stands in for "
                   "tokens_per_run in [tool.seams.limits]. A stopped run exits 3.")
ESTIMATE_HELP = ("Say how many tokens this would take, what it would cost and how long the model would need, then stop. "
                 "Nothing is sent to a model and nothing is changed.")


def add_options(parser: argparse.ArgumentParser, estimate: bool = True) -> None:
    """Add --max-cost, --max-tokens and --estimate to a command that can call a model."""
    cost_cap.add_option(parser)
    parser.add_argument("--max-tokens", type=_tokens, default=None, dest="max_tokens", metavar="N", help=MAX_TOKENS_HELP)
    if estimate:
        parser.add_argument("--estimate", action="store_true", help=ESTIMATE_HELP)


def _tokens(text: str) -> int:
    """Read a number of tokens, such as 50000, 50_000 or 50k."""
    plain = text.lower().replace(",", "").replace("_", "")
    times = {"k": 1_000, "m": 1_000_000}.get(plain[-1:], 1)
    digits = plain[:-1] if times > 1 else plain
    if not (digits.isascii() and digits.isdigit()):
        raise argparse.ArgumentTypeError(f"{text!r} is not a whole number of tokens, such as 50000 or 50k")
    return int(digits) * times


def run_held(work: Callable[[], ExitCode], namespace: argparse.Namespace, settings: Any, root: Path,
             stdout: TextIO, stderr: TextIO) -> ExitCode:
    """Run *work* held to --max-cost, --max-tokens and the project's token limits.

    A run stopped by one exits 3, or 2 when a limit cannot be kept at all. With --estimate it ends at its forecast.
    """
    limit = getattr(namespace, "max_cost", None)
    cap = cost_cap.CostCap(limit, Usage()) if limit is not None else None
    as_json = bool(getattr(namespace, "as_json", False)) or getattr(namespace, "format", "text") == "json"
    only = bool(getattr(namespace, "estimate", False))
    meter = spend.Meter(root, namespace.command, spend.Limits.read(settings, getattr(namespace, "max_tokens", None)))
    ahead = forecast.Forecaster(namespace.command, only, as_json, stdout, stderr)
    try:
        with cost_cap.capped(cap), spend.metered(meter), forecast.forecasting(ahead):
            code = work()
    except forecast.EstimateShown:
        return ExitCode.CLEAN
    except (cost_cap.CostCapReached, spend.TokenLimitReached) as error:
        print(f"{error}{CAP_STOP_FILES.get(namespace.command, '')}", file=stderr)
        if as_json:
            print(json.dumps((cap if isinstance(error, cost_cap.CostCapReached) else meter).stop_record(error), sort_keys=True),
                  file=stdout)
        return ExitCode.STOPPED_AT_CAP
    except cost_cap.CostCapUnpriced as error:
        print(f"Cost cap error. {error}", file=stderr)
        return ExitCode.TOOL_ERROR
    except spend.SpendNotKept as error:
        print(f"Token limit error. {error}", file=stderr)
        return ExitCode.TOOL_ERROR
    if only and code is ExitCode.CLEAN and not as_json:
        print("Estimate. No model calls, so no tokens.", file=stdout)
    ahead.learn(finished=code in (ExitCode.CLEAN, ExitCode.PROBLEMS_FOUND))
    if meter.used and not as_json:
        for line in left_lines(meter):
            print(line, file=stderr)
    return code


def left_lines(meter: spend.Meter) -> list[str]:
    """Say what is left of each limit that reaches past this run."""
    return [f"{max(0, limit - used):,} of {limit:,} tokens are left for {spend.WHERE[key]}."
            for key, limit, used in meter.left() if key != "tokens_per_run"]
