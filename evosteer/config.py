"""Experiment configuration: parsing, defaults and validation of experiment.yaml."""
from __future__ import annotations

import copy
import dataclasses
import json
import re
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import Any, Mapping

import yaml

from . import genome as _genome
from .genome import Genome, GenomeLimits, RulePool, load_pool
from .runner import AUTH_MODES, RunnerConfig
from .sandbox import IsolationConfig
from .tasks import load_tasks

OUTPUT_FORMATS = ("text", "stream-json")
SECRET_FIELD = "KIRO_API_KEY"
EXIT_CONFIG_ERROR = 1
EXIT_PREFLIGHT = 3


class ConfigError(ValueError):
    """Invalid experiment config. `errors` lists every violation; `exit_code` is the CLI code."""

    def __init__(self, errors: list[str], exit_code: int = EXIT_CONFIG_ERROR):
        self.errors = list(errors)
        self.exit_code = exit_code
        super().__init__("invalid experiment config:\n" + "\n".join(f"  - {e}" for e in self.errors))


@dataclass(frozen=True)
class EvalConfig:
    workers: int = 2
    repeats: int = 1
    max_retries: int = 2
    backoff_s: float = 30.0
    racing: bool = True
    elite_k: int = 4


def default_evaluated_agent() -> dict:
    return {
        "name": "evaluated",
        "description": "Solves a benchmark coding task. Prompt is fixed; only steering varies.",
        "prompt": "You are working in a small Python repository. Complete the task. "
        "Run the code you write. Do not ask questions; there is no user.",
        "tools": ["*"],
        "allowedTools": ["*"],
        "resources": ["file://.kiro/steering/**/*.md"],
    }


def default_mutator_agent() -> dict:
    return {
        "name": "mutator",
        "description": "Rewrites steering rules from failure evidence. Outputs JSON only.",
        "prompt": "You improve steering rules for a coding agent. Reply with a single JSON object "
        "matching the schema in the user message and nothing else.",
        "tools": ["read"],
        "allowedTools": ["read"],
        "resources": [],
    }


@dataclass(frozen=True)
class ExperimentConfig:
    name: str
    seed: int
    tasks_dir: Path
    pool_path: Path
    population_size: int = 8
    elite_k: int = 3
    generations: int = 6
    repeats: int = 1
    heldout_repeats: int = 3
    p_crossover: float = 0.7
    p_llm: float = 0.3
    tournament_size: int = 2
    limits: GenomeLimits = field(default_factory=GenomeLimits)
    runner: RunnerConfig = field(default_factory=RunnerConfig)
    evaluated_agent: dict = field(default_factory=default_evaluated_agent)
    mutator_agent: dict = field(default_factory=default_mutator_agent)
    eval: EvalConfig = field(default_factory=EvalConfig)
    isolation: IsolationConfig = field(default_factory=IsolationConfig)
    budget_max_runs: int = 300
    budget_max_credits: float | None = None
    hand_written: tuple[str, ...] = ()


# --------------------------------------------------------------------------- helpers


def _is_int(v: Any) -> bool:
    return isinstance(v, int) and not isinstance(v, bool)


def _is_num(v: Any) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def _section(raw: Mapping[str, Any], key: str, cls: type, errors: list[str],
             overrides: Mapping[str, Any] | None = None) -> Any:
    """Build a dataclass from raw[key] (a mapping) with defaults for omitted fields."""
    data = raw.get(key)
    if data is None:
        data = {}
    if not isinstance(data, Mapping):
        errors.append(f"{key}: must be a mapping")
        return cls()
    known = {f.name: f for f in dataclasses.fields(cls)}
    kwargs: dict[str, Any] = dict(overrides or {})
    for k, v in data.items():
        if k not in known:
            errors.append(f"{key}.{k}: unknown field")
            continue
        default = known[k].default
        if isinstance(default, tuple) and isinstance(v, (list, tuple)):
            v = tuple(v)
        kwargs[k] = v
    try:
        return cls(**kwargs)
    except TypeError as e:  # pragma: no cover - defensive
        errors.append(f"{key}: {e}")
        return cls()


ENV_PASSTHROUGH_ALLOWED = frozenset({
    "KIRO_API_KEY", "PATH", "SYSTEMROOT", "TEMP", "TMP", "LOCALAPPDATA", "APPDATA", "HOME",
    "USERPROFILE", "PATHEXT", "COMSPEC", "WINDIR", "LANG", "LC_ALL", "TZ",
})
_BINARY_STEM = "kiro-cli"
_BINARY_SUFFIXES = ("", ".exe", ".cmd", ".bat", ".ps1")


def check_runner_binary(binary: Any) -> str | None:
    """Error text when `binary` is not a kiro-cli program name or absolute path, else None.

    Pure name check with no environment access; the tool server lifts it with an env flag.
    """
    if not isinstance(binary, str) or not binary.strip():
        return f"runner.binary: must be a non-empty string, got {binary!r}"
    has_sep = "/" in binary or "\\" in binary
    if has_sep and not (Path(binary).is_absolute() or PureWindowsPath(binary).is_absolute()
                        or PurePosixPath(binary).is_absolute()):
        return f"runner.binary: must be a bare program name or an absolute path, got {binary!r}"
    name = re.split(r"[\\/]", binary)[-1].lower()
    if not any(name == _BINARY_STEM + suf for suf in _BINARY_SUFFIXES):
        return (f"runner.binary: the file name must be {_BINARY_STEM} "
                f"(optionally .exe, .cmd, .bat or .ps1), got {binary!r}")
    return None


def _check_runner_fields(runner: Any, errors: list[str]) -> None:
    if not isinstance(runner.binary, str) or not runner.binary.strip():
        errors.append(f"runner.binary: must be a non-empty string, got {runner.binary!r}")
    for key in ("extra_args", "trust_flags", "env_passthrough"):
        v = getattr(runner, key)
        if not isinstance(v, (list, tuple)) or not all(isinstance(i, str) for i in v):
            errors.append(f"runner.{key}: must be a list of strings, got {v!r}")
    pt = runner.env_passthrough
    if isinstance(pt, (list, tuple)) and all(isinstance(i, str) for i in pt):
        for name in pt:
            if name.upper() not in ENV_PASSTHROUGH_ALLOWED:
                errors.append(
                    f"runner.env_passthrough: {name!r} is not allowed; allowed: "
                    f"{', '.join(sorted(ENV_PASSTHROUGH_ALLOWED))}"
                )


def _check_type(errors: list[str], name: str, value: Any, ok: bool, expected: str) -> bool:
    if not ok:
        errors.append(f"{name}: must be {expected}, got {value!r}")
    return ok


def _check_agent(errors: list[str], name: str, agent: Any, mutator: bool) -> None:
    if not isinstance(agent, dict):
        errors.append(f"{name}: must be a mapping")
        return
    if "tools" not in agent or not isinstance(agent["tools"], list):
        errors.append(f"{name}.tools: an explicit list is required")
    if mutator:
        for key in ("tools", "allowedTools"):
            v = agent.get(key)
            if isinstance(v, list):
                for entry in v:
                    if entry != "read":
                        errors.append(
                            f"{name}.{key}: only 'read' is allowed, found {entry!r}"
                        )
            elif key == "allowedTools" and v is not None:
                errors.append(f"{name}.allowedTools: must be a list")
    elif "allowedTools" in agent and not isinstance(agent["allowedTools"], list):
        errors.append(f"{name}.allowedTools: must be a list")
    res = agent.get("resources")
    if not mutator and isinstance(res, list):
        if "file://.kiro/steering/**/*.md" not in res:
            errors.append(
                f"{name}.resources: must include 'file://.kiro/steering/**/*.md'"
            )
    elif not mutator and "resources" in agent:
        errors.append(f"{name}.resources: must be a list")


def _genome_errors(g: Genome, pool: RulePool, limits: GenomeLimits) -> list[str]:
    fn = getattr(_genome, "validate_genome", None)
    if fn is not None:
        return list(fn(g, pool, limits))
    errs: list[str] = []  # fallback until genome.validate_genome exists
    seen: set[str] = set()
    total = 0
    for rid in g.rule_ids:
        if rid in seen:
            errs.append(f"repeated rule id {rid!r}")
        seen.add(rid)
        if rid in pool.rules:
            n = len(pool.rules[rid].text)
            total += n
            if n > limits.max_rule_chars:
                errs.append(f"rule {rid!r} exceeds max_rule_chars ({n} > {limits.max_rule_chars})")
    if not limits.min_rules <= len(g.rule_ids) <= limits.max_rules:
        errs.append(
            f"rule count {len(g.rule_ids)} outside [{limits.min_rules}, {limits.max_rules}]"
        )
    if total > limits.max_total_chars:
        errs.append(f"total rule text {total} chars exceeds max_total_chars {limits.max_total_chars}")
    return errs


# --------------------------------------------------------------------------- public API


def parse_config(raw: Any, base_dir: Path | None = None, *, check_files: bool = True) -> ExperimentConfig:
    """Parse and validate a raw mapping. Raises ConfigError listing every violation.

    With check_files, pool_path and tasks_dir are loaded to validate hand_written ids and
    task splits. Relative paths resolve against base_dir (default: current directory).
    """
    if not isinstance(raw, Mapping):
        raise ConfigError(["config root must be a mapping"])
    # Requirement 24: the key must never come from a file. Never echo its value.
    if any(str(k).upper() == SECRET_FIELD for k in raw):
        raise ConfigError(
            [f"{SECRET_FIELD} must be supplied through the process environment, not the config file"],
            exit_code=EXIT_PREFLIGHT,
        )

    base = Path(base_dir) if base_dir is not None else Path.cwd()
    errors: list[str] = []

    def path_field(key: str, default: str | None) -> Path:
        v = raw.get(key, default)
        if not isinstance(v, str) or not v:
            errors.append(f"{key}: must be a non-empty path string")
            return base
        p = Path(v)
        return p if p.is_absolute() else base / p

    name = raw.get("name")
    if not isinstance(name, str) or not name or not re.fullmatch(r"[A-Za-z0-9._-]+", name):
        errors.append(f"name: must be a non-empty string of letters, digits, '.', '_' or '-'")
        name = "invalid"
    seed = raw.get("seed", 0)
    if not _is_int(seed):
        errors.append(f"seed: must be an integer, got {seed!r}")
        seed = 0
    tasks_dir = path_field("tasks_dir", "tasks")
    pool_path = path_field("pool_path", "rules.yaml")

    defaults = ExperimentConfig(name=name, seed=seed, tasks_dir=tasks_dir, pool_path=pool_path)
    ints = {}
    for key in ("population_size", "elite_k", "generations", "repeats", "heldout_repeats",
                "tournament_size", "budget_max_runs"):
        v = raw.get(key, getattr(defaults, key))
        if _check_type(errors, key, v, _is_int(v), "an integer"):
            ints[key] = v
        else:
            ints[key] = getattr(defaults, key)
    floats = {}
    for key in ("p_crossover", "p_llm"):
        v = raw.get(key, getattr(defaults, key))
        if _check_type(errors, key, v, _is_num(v), "a number"):
            floats[key] = float(v)
        else:
            floats[key] = getattr(defaults, key)

    # Req 19.1 bounds
    pop, elite_k = ints["population_size"], ints["elite_k"]
    if pop < 2:
        errors.append(f"population_size: must be at least 2, got {pop}")
    if elite_k < 1 or elite_k >= pop:
        errors.append(f"elite_k: must satisfy 1 <= elite_k < population_size ({pop}), got {elite_k}")
    for key in ("p_llm", "p_crossover"):
        if not 0.0 <= floats[key] <= 1.0:
            errors.append(f"{key}: must be within [0, 1], got {floats[key]}")
    if ints["repeats"] < 1:
        errors.append(f"repeats: must be at least 1, got {ints['repeats']}")
    if ints["budget_max_runs"] < 1:
        errors.append(f"budget_max_runs: must be at least 1, got {ints['budget_max_runs']}")
    if ints["generations"] < 1:
        errors.append(f"generations: must be at least 1, got {ints['generations']}")
    if ints["heldout_repeats"] < 1:
        errors.append(f"heldout_repeats: must be at least 1, got {ints['heldout_repeats']}")
    if ints["tournament_size"] < 1:
        errors.append(f"tournament_size: must be at least 1, got {ints['tournament_size']}")

    budget_credits = raw.get("budget_max_credits")
    if budget_credits is not None:
        if not _is_num(budget_credits):
            errors.append(f"budget_max_credits: must be a number or null, got {budget_credits!r}")
            budget_credits = None
        elif budget_credits <= 0:
            errors.append(f"budget_max_credits: must be greater than 0, got {budget_credits}")
        else:
            budget_credits = float(budget_credits)

    limits = _section(raw, "limits", GenomeLimits, errors)
    runner = _section(raw, "runner", RunnerConfig, errors)
    isolation = _section(raw, "isolation", IsolationConfig, errors)
    evalc = _section(raw, "eval", EvalConfig, errors,
                     overrides={"repeats": ints["repeats"], "elite_k": elite_k})

    # Runner (Req 6.3, 6.4, 6.13, 7.5)
    if not isinstance(runner.engine_flag, str) or not runner.engine_flag.strip():
        errors.append("runner.engine_flag: must be non-empty; the harness must be pinned")
    if runner.output_format not in OUTPUT_FORMATS:
        errors.append(
            f"runner.output_format: must be one of {list(OUTPUT_FORMATS)}, got {runner.output_format!r}"
        )
    if runner.auth not in AUTH_MODES:
        errors.append(
            f"runner.auth: must be one of {', '.join(AUTH_MODES)}, got {runner.auth!r}"
        )
    if runner.credit_regex is not None:
        if not isinstance(runner.credit_regex, str):
            errors.append("runner.credit_regex: must be a string or null")
        else:
            try:
                re.compile(runner.credit_regex)
            except re.error as e:
                errors.append(f"runner.credit_regex: invalid regular expression ({e})")

    _check_runner_fields(runner, errors)
    # Isolation (Req 18.7)
    if not isinstance(isolation.guard_hook, bool):
        errors.append(f"isolation.guard_hook: must be a boolean, got {isolation.guard_hook!r}")

    # Eval (Req 10.1, 10.3, 11.7)
    if not _is_int(evalc.workers) or evalc.workers < 1:
        errors.append(f"eval.workers: must be an integer >= 1, got {evalc.workers!r}")
    if not _is_int(evalc.repeats) or evalc.repeats < 1:
        errors.append(f"eval.repeats: must be an integer >= 1, got {evalc.repeats!r}")
    if not _is_int(evalc.max_retries) or not 0 <= evalc.max_retries <= 10:
        errors.append(f"eval.max_retries: must be an integer within [0, 10], got {evalc.max_retries!r}")
    if not _is_num(evalc.backoff_s) or evalc.backoff_s < 0:
        errors.append(f"eval.backoff_s: must be a number >= 0, got {evalc.backoff_s!r}")

    # Agents (Req 18.3 - 18.5)
    evaluated_agent = copy.deepcopy(raw["evaluated_agent"]) if "evaluated_agent" in raw else default_evaluated_agent()
    mutator_agent = copy.deepcopy(raw["mutator_agent"]) if "mutator_agent" in raw else default_mutator_agent()
    _check_agent(errors, "evaluated_agent", evaluated_agent, mutator=False)
    _check_agent(errors, "mutator_agent", mutator_agent, mutator=True)

    # hand_written (Req 1.9 shape)
    hw_raw = raw.get("hand_written", ())
    hand_written: tuple[str, ...] = ()
    if hw_raw is None:
        hw_raw = ()
    if not isinstance(hw_raw, (list, tuple)) or not all(isinstance(i, str) for i in hw_raw):
        errors.append("hand_written: must be a list of rule id strings")
    else:
        hand_written = tuple(hw_raw)

    # File-based checks
    if check_files:
        pool: RulePool | None = None
        try:
            pool = load_pool(pool_path, limits)
        except _genome.GenomeError as e:
            errors.append(f"pool_path: {e}")
        if pool is not None and hand_written:
            unknown = [i for i in hand_written if i not in pool.rules]
            for i in unknown:
                errors.append(f"hand_written: unknown rule id {i!r}")
            if not unknown:
                for e in _genome_errors(Genome(hand_written, origin="init"), pool, limits):
                    errors.append(f"hand_written: {e}")
        try:
            tasks = load_tasks(tasks_dir) if tasks_dir.is_dir() else None
        except Exception as e:  # TaskError and I/O errors
            errors.append(f"tasks_dir: {e}")
            tasks = None
        if tasks is None:
            if tasks_dir.is_dir() is False:
                errors.append(f"tasks_dir: directory {str(tasks_dir)!r} does not exist")
        else:
            train = {t.id for t in tasks if t.split == "train"}
            held = {t.id for t in tasks if t.split == "heldout"}
            if not train:
                errors.append("tasks_dir: no train task exists")
            overlap = sorted(train & held)
            if overlap:
                errors.append(f"tasks_dir: task ids in both train and heldout: {overlap}")

    if errors:
        raise ConfigError(errors)

    return ExperimentConfig(
        name=name, seed=seed, tasks_dir=tasks_dir, pool_path=pool_path,
        population_size=pop, elite_k=elite_k, generations=ints["generations"],
        repeats=ints["repeats"], heldout_repeats=ints["heldout_repeats"],
        p_crossover=floats["p_crossover"], p_llm=floats["p_llm"],
        tournament_size=ints["tournament_size"], limits=limits, runner=runner,
        evaluated_agent=evaluated_agent, mutator_agent=mutator_agent, eval=evalc,
        isolation=isolation, budget_max_runs=ints["budget_max_runs"],
        budget_max_credits=budget_credits, hand_written=hand_written,
    )


def load_config(path: Path, *, check_files: bool = True) -> ExperimentConfig:
    """Read experiment.yaml and return a validated config. Raises ConfigError."""
    path = Path(path)
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as e:
        raise ConfigError([f"{path}: cannot read config file ({e.strerror or e})"]) from e
    try:
        raw = yaml.safe_load(text)
    except yaml.YAMLError as e:
        raise ConfigError([f"{path}: cannot parse YAML: {e}"]) from e
    return parse_config(raw if raw is not None else {}, path.resolve().parent, check_files=check_files)


def config_from_dict(d: Any, *, check_files: bool = False) -> ExperimentConfig:
    """Rebuild an ExperimentConfig from a `config_to_dict` snapshot (paths are already resolved)."""
    return parse_config(d, Path.cwd(), check_files=check_files)


def load_snapshot(path: Path) -> ExperimentConfig:
    """Read a config.json snapshot written by `init`. Raises ConfigError."""
    path = Path(path)
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        raise ConfigError([f"{path}: cannot read config snapshot ({e})"]) from e
    return config_from_dict(raw)


def build_hand_written_genome(cfg: ExperimentConfig, pool: RulePool) -> Genome:
    """Hand-written control genome: rule_ids equal cfg.hand_written in order. Raises ConfigError."""
    errors = [f"hand_written: unknown rule id {i!r}" for i in cfg.hand_written if i not in pool.rules]
    g = Genome(rule_ids=tuple(cfg.hand_written), origin="init")
    if not errors:
        errors = [f"hand_written: {e}" for e in _genome_errors(g, pool, cfg.limits)]
    if errors:
        raise ConfigError(errors)
    return g


def config_to_dict(cfg: ExperimentConfig) -> dict:
    """JSON-safe snapshot of the resolved config, including defaulted fields."""
    def conv(v: Any) -> Any:
        if dataclasses.is_dataclass(v) and not isinstance(v, type):
            return {f.name: conv(getattr(v, f.name)) for f in dataclasses.fields(v)}
        if isinstance(v, Path):
            return str(v)
        if isinstance(v, (tuple, list)):
            return [conv(x) for x in v]
        if isinstance(v, dict):
            return {k: conv(x) for k, x in v.items()}
        return v

    return conv(cfg)
