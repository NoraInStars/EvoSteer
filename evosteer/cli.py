"""Command-line entry points: init, run, resume, report, eval-heldout.

Thin wrappers over `evosteer.service`: each command calls the service, prints the result and
returns its exit code.
"""

from __future__ import annotations

import argparse
import sys
from collections.abc import Sequence
from pathlib import Path

from . import service
from .config import ConfigError, ExperimentConfig
from .evolve import generation_rng  # noqa: F401  (re-exported for callers)
from .genome import Genome
from .runner import KiroRunner
from .service import (  # noqa: F401  (re-exported for callers)
    COMPLETE_MARKER,
    RunnerFactories,
    EXIT_BUDGET,
    EXIT_ERROR,
    EXIT_OK,
    EXIT_PREFLIGHT,
    ServiceError,
    ServiceResult,
    check_kiro_cli,
    gen_dir_of,
    load_base_pool,
    make_dry_mutator_runner,
    make_dry_runner,
    run_preflight_checks,
)
from .util import install_log_masking, mask_secret

DEFAULT_RUNS_DIR = Path("runs")
NOT_IMPLEMENTED = "not implemented yet"


class CliError(Exception):
    """An error reported to stderr; `exit_code` becomes the process exit code."""

    def __init__(self, message: str, exit_code: int = EXIT_ERROR):
        super().__init__(message)
        self.exit_code = exit_code


class _Parser(argparse.ArgumentParser):
    """Usage errors exit with code 1 (Requirement 23.5) instead of argparse's 2."""

    def error(self, message: str):  # type: ignore[override]
        raise CliError(f"{self.prog}: {message}", EXIT_ERROR)


# --------------------------------------------------------------------------- injection
# KiroRunner and check_kiro_cli are looked up in this module at call time and handed to the
# service, so tests can patch `cli.KiroRunner` and `cli.check_kiro_cli`.


def _runner_factory(runner_cfg):
    return KiroRunner(runner_cfg)


def _dry_runner():
    return make_dry_runner()


def _dry_mutator_runner():
    return make_dry_mutator_runner()


def _factories() -> RunnerFactories:
    return RunnerFactories(kiro=_runner_factory, dry=_dry_runner, dry_mutator=_dry_mutator_runner)


def _kiro_cli_check(binary: str) -> str | None:
    return check_kiro_cli(binary)


# --------------------------------------------------------------------------- preflight


def preflight(cfg: ExperimentConfig, dry_run: bool, *, home: Path | None = None) -> list[str]:
    """Run all preflight checks. Returns the failed-check messages; [] means pass.

    Informational lines (isolation mode, warnings) go to stderr.
    """
    notes: list[str] = []
    failures = run_preflight_checks(
        cfg, dry_run, home=home, kiro_cli_check=_kiro_cli_check, notes=notes
    )
    for msg in notes:
        print(msg, file=sys.stderr)
    return failures


def warn_if_local_trust_all(cfg: ExperimentConfig) -> None:
    """Print once per invocation that LocalSandbox is not a security boundary (Req 23.9)."""
    msg = service._local_trust_all_warning(cfg)
    if msg:
        print(msg, file=sys.stderr)


# --------------------------------------------------------------------------- commands


def _emit(result: ServiceResult) -> int:
    """Print the service result (stdout on success, stderr on failure) and return its exit code."""
    for w in result.data.get("warnings", ()) or ():
        print(w, file=sys.stderr)
    if result.ok:
        print(result.message)
    else:
        print(f"error: {mask_secret(result.message)}", file=sys.stderr)
    return result.exit_code


def cmd_init(exp: str, config: Path, runs_dir: Path = DEFAULT_RUNS_DIR) -> int:
    return _emit(service.init_experiment(exp, Path(config), runs_dir))


def cmd_run(exp: str, generations: int | None, dry_run: bool, max_runs: int | None,
            runs_dir: Path = DEFAULT_RUNS_DIR) -> int:
    return _emit(service.run_experiment(
        exp, generations=generations, dry_run=dry_run, max_runs=max_runs, runs_dir=runs_dir,
        runner_factory=_factories(), kiro_cli_check=_kiro_cli_check,
    ))


def cmd_resume(exp: str, generations: int | None, max_runs: int | None,
               runs_dir: Path = DEFAULT_RUNS_DIR, dry_run: bool = False) -> int:
    return _emit(service.resume_experiment(
        exp, generations=generations, max_runs=max_runs, dry_run=dry_run, runs_dir=runs_dir,
        runner_factory=_factories(), kiro_cli_check=_kiro_cli_check,
    ))


def cmd_report(exp: str, runs_dir: Path = DEFAULT_RUNS_DIR) -> int:
    return _emit(service.report_experiment(exp, runs_dir))


def cmd_eval_heldout(exp: str, repeats: int | None = None, dry_run: bool = False,
                     runs_dir: Path = DEFAULT_RUNS_DIR) -> int:
    return _emit(service.eval_heldout(
        exp, repeats=repeats, dry_run=dry_run, runs_dir=runs_dir,
        runner_factory=_factories(), kiro_cli_check=_kiro_cli_check,
    ))


def cmd_crew_install(manifest: Path | None = None, agents_dir: Path | None = None,
                     mcp_config: Path | None = None) -> int:
    from . import crew_install

    try:
        lines = crew_install.install(manifest, agents_dir, mcp_config)
    except crew_install.InstallError as e:
        print(f"error: {mask_secret(str(e))}", file=sys.stderr)
        return EXIT_ERROR
    for line in lines:
        print(line)
    return EXIT_OK


def cmd_crew_manifest(template: Path | None = None, output: Path | None = None) -> int:
    from . import crew_install
    try:
        out = crew_install.render_manifest(template, output)
    except crew_install.InstallError as e:
        print(f"error: {mask_secret(str(e))}", file=sys.stderr)
        return EXIT_ERROR
    print(f"manifest written: {out}")
    return EXIT_OK


def run_generations(exp_dir: Path, cfg: ExperimentConfig, start_gen: int, target_gen: int,
                    **kwargs) -> list[Genome]:
    """service.run_generations with ServiceError mapped to CliError (kept for direct callers)."""
    kwargs.setdefault("runner_factory", _factories())
    try:
        return service.run_generations(exp_dir, cfg, start_gen, target_gen, **kwargs)
    except ServiceError as e:
        raise CliError(str(e), e.exit_code) from e


# --------------------------------------------------------------------------- parsing / main


def build_parser() -> argparse.ArgumentParser:
    p = _Parser(prog="evosteer", description="Evolve Kiro steering documents.")
    p.add_argument("--runs-dir", type=Path, default=DEFAULT_RUNS_DIR,
                   help="directory holding experiment directories (default: runs)")
    sub = p.add_subparsers(dest="command", required=True, parser_class=_Parser)

    s = sub.add_parser("init", help="create an experiment directory")
    s.add_argument("experiment")
    s.add_argument("--config", type=Path, required=True, help="path to experiment.yaml")

    s = sub.add_parser("run", help="run the evolutionary loop")
    s.add_argument("experiment")
    s.add_argument("--generations", type=int, default=None)
    s.add_argument("--dry-run", action="store_true", help="use a fake runner (offline)")
    s.add_argument("--max-runs", type=int, default=None)

    s = sub.add_parser("resume", help="resume an interrupted run")
    s.add_argument("experiment")
    s.add_argument("--generations", type=int, default=None)
    s.add_argument("--max-runs", type=int, default=None)
    s.add_argument("--dry-run", action="store_true", help="use a fake runner (offline)")

    s = sub.add_parser("report", help="write plots and diffs")
    s.add_argument("experiment")

    s = sub.add_parser("eval-heldout", help="evaluate on held-out tasks")
    s.add_argument("experiment")
    s.add_argument("--repeats", type=int, default=None)
    s.add_argument("--dry-run", action="store_true")

    s = sub.add_parser("crew-install", help="install the Kiro Crew agent and MCP entry")
    s.add_argument("--manifest", type=Path, default=None, help="path to app.json")
    s.add_argument("--agents-dir", type=Path, default=None, help="Kiro agents directory")
    s.add_argument("--mcp-config", type=Path, default=None, help="MCP registration JSON file")
    s = sub.add_parser("crew-manifest",
                       help="render app.template.json into app.json for this machine")
    s.add_argument("--template", type=Path, default=None, help="path to app.template.json")
    s.add_argument("--output", type=Path, default=None, help="app.json to write")
    return p


def _dispatch(ns: argparse.Namespace) -> int:
    runs_dir: Path = ns.runs_dir
    if ns.command == "init":
        return cmd_init(ns.experiment, ns.config, runs_dir)
    if ns.command == "run":
        return cmd_run(ns.experiment, ns.generations, ns.dry_run, ns.max_runs, runs_dir)
    if ns.command == "resume":
        return cmd_resume(ns.experiment, ns.generations, ns.max_runs, runs_dir, ns.dry_run)
    if ns.command == "report":
        return cmd_report(ns.experiment, runs_dir)
    if ns.command == "eval-heldout":
        return cmd_eval_heldout(ns.experiment, ns.repeats, ns.dry_run, runs_dir)
    if ns.command == "crew-install":
        return cmd_crew_install(ns.manifest, ns.agents_dir, ns.mcp_config)
    if ns.command == "crew-manifest":
        return cmd_crew_manifest(ns.template, ns.output)
    raise CliError(f"unknown command {ns.command!r}")


def main(argv: Sequence[str] | None = None) -> int:
    install_log_masking()
    try:
        ns = build_parser().parse_args(list(argv) if argv is not None else None)
        return _dispatch(ns)
    except SystemExit as e:  # --help
        return e.code if isinstance(e.code, int) else EXIT_OK
    except CliError as e:
        print(f"error: {mask_secret(str(e))}", file=sys.stderr)
        return e.exit_code
    except ConfigError as e:
        print(f"error: {mask_secret(str(e))}", file=sys.stderr)
        return e.exit_code
    except Exception as e:  # noqa: BLE001 - last-resort mapping to exit code 1
        print(f"error: {mask_secret(f'{type(e).__name__}: {e}')}", file=sys.stderr)
        return EXIT_ERROR


if __name__ == "__main__":
    raise SystemExit(main())
