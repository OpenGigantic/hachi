"""Measure what the desktop app costs in memory, CPU, and wakeups.

Usage:
    uv run python -m benchmarks.desktop                                 # everything
    uv run python -m benchmarks.desktop --parts app --most-turns 30     # about 3 minutes a trial
    uv run python -m benchmarks.desktop --output results.json
    uv run python -m benchmarks.desktop --check                         # fail when over budget

This runs on macOS only. It opens windows, which have to stay in view while it measures them, and
your terminal needs the Accessibility permission to close and hide them. The app and the gateway
get a home folder and a port of their own, so your own Hachi isn't touched.

Build the web UI first: `npm ci --prefix frontend` and `npm run build --prefix frontend`.
"""

from __future__ import annotations

import argparse
import logging
import sys
from collections.abc import Callable
from functools import partial
from pathlib import Path

from benchmarks.desktop.budgets import BUDGETS, collect_figures, find_excesses
from benchmarks.desktop.build import build_app
from benchmarks.desktop.environment import read_environment
from benchmarks.desktop.page import PageError
from benchmarks.desktop.report import Results, format_results, save_results
from benchmarks.desktop.results import summarize_soak, summarize_trials
from benchmarks.desktop.scenario import Trial, run_app_trial, run_chrome_trial
from benchmarks.desktop.soak import run_soak
from benchmarks.desktop.window import WindowError, may_control_windows

PARTS = ("app", "chrome", "soak")


def main() -> int:
    """Run the benchmark, and return the exit status."""
    options = _parse_arguments()
    logging.basicConfig(format="%(message)s", level=logging.INFO)
    if sys.platform != "darwin" or not may_control_windows():
        print("This needs macOS, and the Accessibility permission for your terminal.")
        return 2
    environment = read_environment()
    binary = options.app or build_app()
    most_turns = options.most_turns
    app_trials, chrome_trials = [], []
    # Taking turns spreads a change in the load of the computer over both.
    for _ in range(options.trials):
        if "app" in options.parts:
            app_trials.append(_repeat_if_disturbed(partial(run_app_trial, binary, most_turns)))
        if "chrome" in options.parts:
            chrome_trials.append(_repeat_if_disturbed(partial(run_chrome_trial, most_turns)))
    soak = None
    if "soak" in options.parts:
        soak = summarize_soak(run_soak(binary, options.rounds, options.rest_minutes))
    results = Results(
        environment,
        summarize_trials(app_trials) if app_trials else None,
        summarize_trials(chrome_trials) if chrome_trials else None,
        soak,
    )
    print(format_results(results))
    if options.output:
        save_results(results, BUDGETS, options.output)
    if options.check:
        excesses = find_excesses(collect_figures(results.app, results.soak), BUDGETS)
        print("\n".join(excesses) or "Every figure is within its budget.")
        return 1 if excesses else 0
    return 0


def _repeat_if_disturbed(run: Callable[[], Trial]) -> Trial:
    """Run a trial, and once more if someone used the window or kept it covered."""
    try:
        return run()
    except (PageError, WindowError) as error:
        logging.warning("This trial doesn't count, so it runs again: %s", error)
        return run()


def _parse_arguments() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Measure what the desktop app costs.")
    parser.add_argument("--parts", nargs="+", choices=PARTS, default=PARTS)
    parser.add_argument("--trials", type=int, default=3, help="runs of each part but the soak")
    parser.add_argument("--most-turns", type=int, default=300, help="leave out longer chats")
    parser.add_argument("--rounds", type=int, default=40, help="conversations in the soak")
    parser.add_argument("--rest-minutes", type=float, default=10, help="the soak's time at rest")
    parser.add_argument("--app", type=Path, help="measure this program instead of a new build")
    parser.add_argument("--output", type=Path, help="save the results as JSON")
    parser.add_argument("--check", action="store_true", help="fail when a figure is over budget")
    return parser.parse_args()


if __name__ == "__main__":
    sys.exit(main())
