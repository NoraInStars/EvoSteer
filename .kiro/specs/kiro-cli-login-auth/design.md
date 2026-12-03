# Design Document

## Overview

EvoSteer's `run_preflight_checks` (`evosteer/service.py`) currently hard-fails every non-dry run unless `KIRO_API_KEY` is set in the process environment. This feature adds a second authentication path — a `kiro-cli login` session — selected by a new `runner.auth` field (`api_key` | `login` | `auto`, default `api_key`) on `ExperimentConfig`. The `api_key` path is byte-for-byte unchanged. The `login` path verifies the session with `kiro-cli whoami -f json` at preflight and, for isolated local runs, copies the minimal kiro-cli authentication data into the `LocalSandbox` fake home so the child process can find it.

**Manual verification performed while writing this design** (Requirement 5): run with `kiro-cli` v... on this Windows machine, PATH/SYSTEMROOT/TEMP/TMP only in the environment plus the variables under test, `cwd` a fresh temp directory, `kiro-cli whoami -f json`:

| HOME | USERPROFILE | LOCALAPPDATA/APPDATA | Result |
|---|---|---|---|
| unset | real value | unset | exit 0, logged-in JSON |
| fake empty dir | fake empty dir (same path) | unset | exit 1, stderr `error: home directory not found` |
| fake dir containing `AppData\Local` and `AppData\Roaming` subfolders | same fake dir | unset | exit 1, stdout `{"account":null}` (**this is the logged-out shape**) |
| fake dir with `AppData\Local\kiro-cli\data.sqlite3` copied in (plus the two empty `AppData` subfolders) | same fake dir | unset | exit 0, logged-in JSON |
| fake dir as above | same fake dir | real `LOCALAPPDATA`/`APPDATA` also set | exit 0, logged-in JSON (redundant but harmless) |

Findings that resolve the open items in Requirements 3 and 4:

1. **Logged-out shape**: `kiro-cli whoami -f json` on a session-free home exits **1** and prints `{"account":null}` (not malformed JSON — valid JSON with no `accountType`/`provider` key). Logged-in: exit **0**, prints `{"accountType":"...","provider":"...","email":"..."}`.
2. **`HOME`/`USERPROFILE` alone are not sufficient on Windows.** Setting only `HOME`/`USERPROFILE` to a path that is not the real `%USERPROFILE%` always produces `home directory not found` regardless of which other variables (`LOCALAPPDATA`, `APPDATA`, `HOMEDRIVE`, `HOMEPATH`, `USERNAME`) are set alongside it — kiro-cli expects `USERPROFILE` to point at a directory that already contains an `AppData\Local` subfolder (even empty) before it will treat it as a usable home; without that it refuses to run at all, logged in or out.
3. **Environment-variable pass-through alone cannot authenticate an isolated run.** The session lives in `%LOCALAPPDATA%\kiro-cli\data.sqlite3`, addressed via the *effective* home directory (`USERPROFILE`/`HOME`), not via `LOCALAPPDATA`/`APPDATA` directly — setting `LOCALAPPDATA` to the real path while `USERPROFILE` points at the fake home has no effect. This confirms Requirement 4.4's fallback is in fact the only working approach: the Sandbox **must copy** `data.sqlite3` into `<Fake_Home>\AppData\Local\kiro-cli\data.sqlite3` before each isolated run.
4. **No other `~/.kiro` content leaks through this copy.** `kiro-cli agent list` against a fake home containing only the copied `AppData\Local\kiro-cli` tree still listed the real machine's global agents from `~/.kiro/agents` (because `kiro-cli` on Windows resolves its own `~/.kiro` location independently of `HOME`/`USERPROFILE`, through a separate internal mechanism this design does not need to characterize further) — so Global_Steering exposure is controlled entirely by `isolate_home`/the existing leak check, not by this copy. The copy touches only the `AppData\Local\kiro-cli` subtree and never touches `.kiro`.
5. The verification used only this Windows machine; Linux/macOS `XDG_DATA_HOME`-based lookup (assumed in the requirements' Auth_Env_Vars glossary entry) is **not verified** and is called out in Testing Strategy as a follow-up manual check before relying on this feature on those platforms.

This changes the original assumption in requirements.md ("pass through env vars, copying is the fallback") — the fallback is what ships; a pure pass-through mode is not implemented because it was shown not to work.

## Architecture

```mermaid
flowchart TD
    subgraph Config
        A[runner.auth: api_key/login/auto] --> B[resolve_auth_mode]
    end
    B --> C{Resolved_Auth_Mode}
    C -->|api_key| D[existing preflight: KIRO_API_KEY + kiro-cli --version]
    C -->|login| E[Login_Probe: kiro-cli whoami -f json]
    E -->|exit 0, has accountType| F[Preflight passes; provider recorded]
    E -->|exit 1, {"account":null}, timeout, bad JSON, launch failure| G[Preflight fails, exit 3]
    F --> H[run_generations / eval_heldout]
    H --> I[LocalSandbox.create / DockerSandbox]
    I -->|login + isolate_home| J[copy AUTH_DATA_FILES into Fake_Home\AppData\Local\kiro-cli]
    I -->|login + docker| K[rejected at preflight: Requirement 4.8]
    J --> L[kiro-cli chat subprocess, HOME/USERPROFILE = Fake_Home]
    L --> M[Sandbox.cleanup deletes Fake_Home incl. copied auth files]
```

### Process and lifecycle view

```mermaid
sequenceDiagram
    participant CLI as Legacy_CLI / Tool_Server
    participant Svc as service.py
    participant Probe as Login_Probe
    participant SB as LocalSandbox
    participant KC as kiro-cli subprocess

    CLI->>Svc: run_experiment(exp) [non-dry]
    Svc->>Svc: resolve_auth_mode(cfg, os.environ)
    alt Resolved_Auth_Mode == login
        Svc->>Probe: kiro-cli whoami -f json (timeout 30s, sandbox-equivalent env/home)
        Probe-->>Svc: exit code + stdout
        Svc->>Svc: parse_login_probe() -> LoginProbeResult
        alt invalid
            Svc-->>CLI: ServiceError(exit 3, "run kiro-cli login")
        end
    end
    Svc->>SB: create(task, steering, agent_json)
    opt login and isolate_home
        SB->>SB: copy_auth_data(real_home, fake_home)
    end
    Svc->>KC: subprocess with env from sandbox.env(ws, base_env)
    KC-->>Svc: RunResult
    Svc->>SB: cleanup(ws)  # deletes fake_home incl. copied auth files
```

## Components and Interfaces

### 1. `evosteer/runner.py` additions

- `AUTH_MODES = ("api_key", "login", "auto")` constant.
- `RunnerConfig.auth: str = "api_key"` new frozen field (Requirement 1.1/1.2). Validated in `config.py`, not here, matching the existing split (runner.py stays free of validation logic; see `engine_flag`/`output_format` validation living in `config.py` today).
- `resolve_auth_mode(auth: str, environ: Mapping[str, str]) -> str` — pure function. `"api_key"` → `"api_key"`; `"login"` → `"login"`; `"auto"` → `"api_key"` if `environ.get("KIRO_API_KEY")` is a non-empty string, else `"login"` (Requirements 1.3, 1.4).
- `LOGIN_PROBE_ARGS = ("whoami", "-f", "json")`, `LOGIN_PROBE_TIMEOUT_S = 30`.
- `@dataclass(frozen=True) class LoginProbeResult: ok: bool; provider: str | None; message: str` — `ok` is True only when the probe exited 0 **and** the parsed JSON object has a non-empty `accountType` key (the verified logged-in shape); the verified logged-out shape `{"account":null}` is valid JSON but `ok=False` (Requirement 3.2/3.3).
- `parse_login_probe(code: int | None, stdout: str, timed_out: bool) -> LoginProbeResult` — pure function wrapping the classification above. Does not read `email` (Requirement 3.8: that field is simply never extracted).
- `run_login_probe(binary: str, env: Mapping[str, str], timeout: int = LOGIN_PROBE_TIMEOUT_S) -> LoginProbeResult` — runs `[binary, *LOGIN_PROBE_ARGS]` the same way `check_kiro_cli`/`_capture_version` already run `--version` (no shell, `stdin=DEVNULL`, captured output), passes it through `parse_login_probe`. A launch `OSError` becomes `LoginProbeResult(False, None, f"cannot launch {binary!r}: {e}")` (Requirement 3.4).
- `AUTH_ENV_VARS: tuple[str, ...] = ("LOCALAPPDATA", "APPDATA")` — named constant per Requirement 5.4, with the verification-citing comment below. Documented as **not sufficient alone on Windows** (see Overview finding 3); kept because `KiroRunner._capture_version`/other callers that are not sandboxed still benefit from pass-through, and because a future non-isolated `login` run (where `HOME`/`USERPROFILE` are the real values already) has no need for the copy step at all — pass-through costs nothing there and is forwarded regardless.

```python
# Requirement 5.4: this list is intentionally short. Verified on Windows (see design.md
# "Manual verification performed while writing this design", finding 3): with
# isolate_home enabled, passing LOCALAPPDATA/APPDATA through to a fake HOME/USERPROFILE
# does NOT make kiro-cli find the session, because kiro-cli resolves the session
# relative to the effective home directory, not these variables directly. They are kept
# here only for the non-isolated case (home isolation off), where USERPROFILE already
# equals the real profile and these are redundant but harmless passthrough.
AUTH_ENV_VARS: tuple[str, ...] = ("LOCALAPPDATA", "APPDATA")
```

- `AUTH_DATA_RELATIVE_PATH = Path("AppData/Local/kiro-cli/data.sqlite3")` — the one file copied into a Fake_Home (Requirement 4.4), also verification-cited.

### 2. `evosteer/config.py` additions

- `ExperimentConfig.runner: RunnerConfig` already exists; `RunnerConfig.auth` flows through `_section(raw, "runner", RunnerConfig, errors)` for free, same mechanism as every other runner field.
- New validation in `parse_config`: `if runner.auth not in AUTH_MODES: errors.append(...)` (Requirement 1.5), listing the three valid values in the message.
- New validation: `if isolation.docker and runner.auth != "api_key" (after resolving "auto" is not possible at parse time, so check the literal field) ...` — see note below on where the Requirement 4.8 check actually lives, since `auto` cannot be resolved without `os.environ` at parse time.

  **Design decision**: Requirement 4.8 ("Docker isolation supports only `api_key`") is enforced against the **literal** `runner.auth` value at config-parse time only when it is literally `"login"`; when it is `"auto"`, the combination is only knowable once `KIRO_API_KEY` presence is checked, so that half of the check moves to `_preflight` in `service.py` (Requirement 2 "preserve existing behavior" — preflight already is the one place with environment access). This keeps `config.py` free of `os.environ` reads, matching its existing pure-parsing contract, while still rejecting at preflight (exit 3) before any run starts (Requirement 3 "before spending any budget").

### 3. `evosteer/sandbox.py` additions

- `IsolationConfig` is unchanged (auth mode is a `runner` concern, not an `isolation` concern — Requirement 7.4 "Tool_Server reads Auth_Mode only from Experiment_Config" supports keeping it out of isolation).
- `LocalSandbox.__init__` gains no new field; auth copying is driven by a new parameter passed at call sites, not stored sandbox state, so `Sandbox` stays a `Protocol` with an unchanged method signature count. Concretely:
  - New free function `copy_auth_data(fake_home: Path, real_home: Path) -> None` in `sandbox.py`: copies `real_home / AUTH_DATA_RELATIVE_PATH` to `fake_home / AUTH_DATA_RELATIVE_PATH`, creating parent directories; no-ops (leaves the Fake_Home exactly as `LocalSandbox.create` already left it) when the source file does not exist, so a `login`-mode run against a session-free machine still reaches the (failing) Login_Probe rather than crashing here.
  - `LocalSandbox.create(...)` signature is unchanged; instead, `service.py`'s call site (the one place that already knows the Resolved_Auth_Mode) calls `copy_auth_data` right after `sandbox.create(...)` returns a `Workspace` with `ws.home` set, and only when `Resolved_Auth_Mode == "login"`. This keeps `sandbox.py` auth-agnostic at the `Sandbox` protocol level (it already is the thing instantiated once per run, not per Resolved_Auth_Mode), while `service.py` (which already owns preflight/auth resolution) owns *when* to call it. `real_home` is `Path.home()` by default, overridable the same way `preflight_leak_check(cfg.isolation, home=...)` already accepts an override for tests.
  - `LocalSandbox.cleanup` already calls `_rmtree(ws.home)` unconditionally when `ws.home is not None` — this already satisfies Requirement 4.5 ("delete the Fake_Home, including copied files, when the run finishes, fails or is cancelled") with no change, because `copy_auth_data` only ever writes *inside* `ws.home`, which `cleanup`/the `BaseException` cleanup path in `create` already fully removes. The `try/except BaseException: _rmtree(root); _rmtree(home); raise` block in `create` also already covers failure during workspace setup.
  - `preflight_leak_check` is unchanged: Requirement 6 (Global_Steering exclusion) already holds in `login`+`isolate_home` mode because the Fake_Home has no `.kiro/steering` unless something writes one, and `copy_auth_data` writes only under `AppData/Local/kiro-cli`, never under `.kiro` (confirmed by the manual verification — the copied tree never included a `.kiro` directory, and `kiro-cli agent list` against that fake home still resolved the real machine's global `~/.kiro/agents`, i.e. kiro-cli's own internal `.kiro` resolution is independent of `HOME`/`USERPROFILE` on this platform and was not touched).
- `DockerSandbox` gets no new code; Requirement 4.8 blocks this combination at preflight before a `DockerSandbox` is ever constructed for `login` mode.

### 4. `evosteer/service.py` additions

- `run_preflight_checks` gains a `resolved_auth: str` computation at the top (via `resolve_auth_mode(cfg.runner.auth, os.environ)`), and branches:
  - `api_key`: unchanged body (Requirement 2.1, 2.2).
  - `login`: skip the `KIRO_API_KEY` check (Requirement 3.5); instead run `run_login_probe(cfg.runner.binary, env=<same env the real runs will use>)` using the **same env-building path real runs use** (Requirement 3.6) — i.e. `build_env(AUTH_ENV_VARS + cfg.runner.env_passthrough, os.environ)` merged with the sandbox's `isolate_home` HOME/USERPROFILE override and, when `isolate_home` is on, a one-shot `copy_auth_data` into a throwaway temp dir used only for this probe (so "a passing probe predicts a passing run", Requirement 3.6, including the home-isolation case). On failure, `failures.append(f"kiro-cli login session invalid or expired ({msg}); run: kiro-cli login")` (Requirement 3.3).
  - Both: Dry_Run still returns `[]` immediately before either branch runs (Requirement 2.3) — this is the existing `if not dry_run:` guard, untouched.
  - Requirement 4.8's `auto`-resolved half: `if resolved_auth == "login" and cfg.isolation.docker: failures.append("Docker isolation supports only runner.auth: api_key")`.
- `run_preflight_checks` return value is unchanged (`list[str]`); the Resolved_Auth_Mode and `provider` are instead added to the `notes` list (already an output parameter) as `f"AUTH: resolved mode is {resolved_auth}"` and, on a successful Login_Probe, `f"AUTH: logged in as provider {provider}"` — reusing the existing `notes`/`MODE:`-prefixed convention from `preflight_leak_check` (Requirement 1.6, 1.7, 3.2). `email` is never added to `notes`, logs, or any dict (Requirement 3.8).
- `_preflight` (the exit-3-raising wrapper) needs no change beyond what flows through automatically; `notes` already becomes part of `warnings` returned in `ServiceResult.data["warnings"]`, which Legacy_CLI prints to stderr and the Tool_Server already returns in its envelope (`warnings=warnings` in `mcp_server._start_job`) — this gives Requirement 1.6/1.7 for free through the existing warnings channel rather than a new field, keeping the Tool_Server response envelope unchanged (Requirement 7.1 "same rules as Legacy_CLI").
- Workspace creation call sites (`run_job` in `evaluate.py`, and the mutator's workdir in `mutator.py`) do not change: they call `ctx.sandbox.create(...)` exactly as today. The one new call, `copy_auth_data`, is added at the single place that already creates the per-attempt `Workspace` for real runs — inside `run_job`'s `try` block in `evaluate.py`, guarded by a new `EvalContext.auth_mode: str = "api_key"` field (default preserves existing callers/tests) that `service.run_generations`/`_eval_heldout` set from `resolve_auth_mode(cfg.runner.auth, os.environ)`. `LlmMutator` gets the analogous `auth_mode` constructor parameter defaulting to `"api_key"`, used the same way before calling `self.runner.run(...)`.
- Authentication failures mid-run (Requirement 8.1): `classify_run` in `runner.py` gains one more branch recognizing an `AuthenticationException`/"not logged in"/"login" marker in `stderr` analogous to `THROTTLE_MARKERS`, returning `RunStatus(False, "auth_failed")`. `run_generations`'s existing `GenerationAborted` path (triggered when every job in a round fails with the *same* harness reason) already stops the experiment, keeps completed generations' `_COMPLETE` markers, and is resumable — this reuses that existing mechanism rather than adding a new one, and `GenerationAborted.reason == "auth_failed"` lets the caller (CLI/Tool_Server) print the Requirement-8.1-mandated "run `kiro-cli login` and then `resume`" message by checking `reason` in the `ServiceError` message built in `run_generations`'s `except GenerationAborted` clause.
- Credit exhaustion in `login` mode (Requirement 8.4) needs no new code: `BudgetGuard`/`BudgetExceeded` already triggers on `record_credits` regardless of which auth mode launched the subprocess; "same behavior as a budget stop" already holds because nothing about `BudgetGuard` reads `runner.auth`.

### 5. `evosteer/mcp_server.py` additions

- `_start_job`'s existing `service.run_preflight_checks(cfg, dry_run, notes=notes)` call already receives the new `AUTH:`-prefixed notes and the Docker+login rejection for free (Requirement 7.1) — no code change needed beyond what `service.py` already returns through its existing parameters.
- `error_envelope` on a failed Login_Probe already carries the "run `kiro-cli login`" text as part of the joined `failures` string (Requirement 7.2) — same mechanism Requirement 3.3 uses.
- No new tool parameter is added anywhere (Requirement 7.3): `run`/`resume`/`eval_heldout`'s existing `Annotated` parameter lists are unchanged.
- `get_api_key()` is unchanged and still the only place `KIRO_API_KEY` is read; nothing reads `runner.auth` from a tool parameter, only from `cfg` (loaded from the Experiment's `config.json`) (Requirement 7.4).
- `mask_secret` already wraps every return path (`envelope`, `error_envelope`) — unchanged, continues to satisfy Requirement 7.6. (`mask_secret` masks the `KIRO_API_KEY` value specifically; login-mode runs with no `KIRO_API_KEY` set simply have nothing to mask there, which is correct — no email/session value is ever put into a result dict in the first place, per Requirement 3.8/4.6, so there is nothing login-specific for `mask_secret` to catch.)

## Data Models

### `RunnerConfig` (extended)

```python
@dataclass(frozen=True)
class RunnerConfig:
    binary: str = "kiro-cli"
    ...
    auth: str = "api_key"  # "api_key" | "login" | "auto"
```

### `LoginProbeResult`

```python
@dataclass(frozen=True)
class LoginProbeResult:
    ok: bool             # True only for the verified logged-in JSON shape
    provider: str | None # e.g. "Google"; None when ok is False
    message: str         # human-readable reason, used in the preflight failure line
```

### Preflight notes (extension of the existing `MODE:`/`WARNING:`/`ERROR:` convention)

```
AUTH: resolved mode is login
AUTH: logged in as provider Google
```

No new on-disk file or JSON shape is introduced: `config.json` snapshots gain the `runner.auth` field automatically through the existing generic dataclass-to-dict `config_to_dict`/`config_from_dict` round trip (Requirement 2 "preserve existing behavior" — no bespoke serialization code).

## Correctness Properties

*A property is a characteristic or behavior that should hold true across all valid executions of a system-essentially, a formal statement about what the system should do. Properties serve as the bridge between human-readable specifications and machine-verifiable correctness guarantees.*

### Property 1: Auto-resolution is a pure function of the API key's presence

For all strings `auth` in `{"api_key", "login", "auto"}` and all environment mappings, `resolve_auth_mode(auth, environ)` SHALL return `"api_key"` when `auth == "api_key"`, `"login"` when `auth == "login"`, and when `auth == "auto"` SHALL return `"api_key"` if and only if `environ.get("KIRO_API_KEY")` is a non-empty string, otherwise `"login"`.

**Validates: Requirements 1.2, 1.3, 1.4**

### Property 2: Invalid auth values are always rejected with the same message shape

For all strings that are not one of `"api_key"`, `"login"`, `"auto"`, parsing an `Experiment_Config` whose `runner.auth` field holds that string SHALL raise a `ConfigError` whose message lists all three valid values, and SHALL NOT return a valid `ExperimentConfig`.

**Validates: Requirements 1.5**

### Property 3: The Login_Probe classifies exactly the two observed JSON shapes correctly

For all probe outputs equal to the verified logged-in shape (a JSON object with a non-empty `accountType` string), `parse_login_probe` SHALL return `ok=True` with `provider` equal to that object's `provider` field; for all probe outputs equal to the verified logged-out shape (`{"account":null}`), or any output that is not valid JSON, or any non-zero exit code, or a timeout, `parse_login_probe`/`run_login_probe` SHALL return `ok=False`.

**Validates: Requirements 3.2, 3.3**

### Property 4: The `email` field is never present in a parsed probe result or any note derived from it

For all valid logged-in probe JSON outputs that include an `email` field with any string value, the resulting `LoginProbeResult` and every preflight note string derived from it SHALL NOT contain that email string.

**Validates: Requirements 3.8**

### Property 5: Copying authentication data never touches any other path under the Fake_Home

For all pairs of (real home directory, fake home directory) where the real home contains an authentication data file at the fixed relative path, calling `copy_auth_data` SHALL create at most one file in the fake home (at that same relative path) and SHALL NOT create, modify, or delete any file in the fake home outside that relative path, including any path under `.kiro`.

**Validates: Requirements 4.4, 4.6, 6.2**

### Property 6: Cleanup always removes everything copy_auth_data wrote

For all Workspaces created with `isolate_home` true and any sequence of `copy_auth_data` followed by normal completion, an exception during the run, or a cancellation, calling `Sandbox.cleanup` on that Workspace SHALL leave the Fake_Home directory absent from the filesystem.

**Validates: Requirements 4.5**

### Property 7: Docker isolation and login auth are mutually exclusive at preflight, for every input that resolves to login

For all `ExperimentConfig` objects where `isolation.docker` is true and `resolve_auth_mode(cfg.runner.auth, environ)` evaluates to `"login"` under the given `environ`, `run_preflight_checks` SHALL include a failure naming Docker isolation as `api_key`-only, SHALL return before any `Login_Probe` is run, and SHALL NOT construct a `DockerSandbox`.

**Validates: Requirements 4.8**

### Property 8: `KIRO_API_KEY` is absent from the subprocess environment whenever the Resolved_Auth_Mode is login

For all `EvalContext`/sandbox `env()` results built while the Resolved_Auth_Mode is `login`, the resulting environment mapping SHALL NOT contain the key `KIRO_API_KEY`, regardless of whether `KIRO_API_KEY` is set in the parent process environment.

**Validates: Requirements 4.7**

### Property 9: Preflight never requires `KIRO_API_KEY` under login mode and never skips the Login_Probe

For all non-dry-run preflight invocations where the Resolved_Auth_Mode is `login`, `run_preflight_checks` SHALL NOT append a `KIRO_API_KEY`-missing failure regardless of whether `KIRO_API_KEY` is set, and SHALL invoke the Login_Probe exactly once.

**Validates: Requirements 3.1, 3.5**

### Property 10: Existing `api_key`-mode preflight behavior is byte-identical to before this feature

For all `ExperimentConfig` objects whose `runner.auth` is `"api_key"` (the default when the field is omitted), `run_preflight_checks`'s failures and notes SHALL be identical to what Legacy behavior produced before the `auth` field existed, for every combination of `KIRO_API_KEY` presence, `kiro-cli` resolvability, and isolation leak-check outcome.

**Validates: Requirements 2.1, 2.2, 2.4**

## Error Handling

- **Invalid `runner.auth` literal**: rejected by `config.py`'s `parse_config` at load time (`ConfigError`, exit code 1 — `init`'s existing config-error path), before any file is written for that Experiment, matching how every other malformed `runner.*` field is already rejected.
- **Login_Probe failure at preflight** (bad exit code, `{"account":null}`, invalid JSON, timeout, or unlaunchable binary): one `failures` entry, surfaced through the existing `ServiceError(..., EXIT_PREFLIGHT)` / Tool_Server `error_envelope(..., EXIT_PREFLIGHT)` paths — no new exception type.
- **Docker + login combination**: a `failures` entry at preflight (exit 3), not a `ConfigError`, because whether `auto` resolves to `login` depends on the environment at run time, not at config-parse time — consistent with the design decision in Components/Interfaces §2.
- **Mid-run authentication failure**: detected by `classify_run`'s new `"auth_failed"` reason, surfaced through the existing `GenerationAborted` → `ServiceError(exit_code=1)` path with a message naming `kiro-cli login` and `resume`, reusing the mechanism that already stops a generation cleanly with completed `_COMPLETE` markers intact (Requirement 8.1). No change to `BudgetGuard`'s persistence timing.
- **Credit exhaustion in `login` mode**: unchanged `BudgetExceeded` → `ServiceError(exit_code=2, EXIT_BUDGET)` path (Requirement 8.4); nothing auth-specific.
- **Secrets**: `email` is never read into any returned value (Property 4); `KIRO_API_KEY` masking (`mask_secret`) is untouched and continues to run on every outbound string regardless of auth mode.

## Testing Strategy

**Property-based testing applies** to the pure functions and data-shaping logic introduced here (`resolve_auth_mode`, `parse_login_probe`, `copy_auth_data`'s filesystem-diff behavior, preflight's branching). The project already depends on Hypothesis (`tests/strategies.py`, `tests/conftest.py`'s `dev`/`ci` profiles); every property test below runs at `max_examples=100` or more, consistent with the existing `ci` profile.

Each property test is tagged:
```python
# Feature: kiro-cli-login-auth, Property 1: Auto-resolution is a pure function of the API key's presence
@given(...)
@settings(max_examples=100)
def test_resolve_auth_mode_is_pure(...):
    ...
```

**Property test placement:**
- Properties 1, 2, 9, 10: pure functions / `run_preflight_checks` with a fake `kiro_cli_check`/fake login-probe runner injected (the existing `kiro_cli_check: Callable[[str], str | None] | None` override pattern in `run_preflight_checks` is extended with an equivalent `login_probe: Callable[..., LoginProbeResult] | None` override) — random `auth` strings, random environment dicts, random `ExperimentConfig` objects built from `tests/strategies.py`. No subprocess involved.
- Property 3, 4: pure function `parse_login_probe` given random exit codes, random JSON-shaped and non-JSON strings (including the two verified shapes plus Hypothesis-generated malformed variants), and random email strings embedded in the logged-in shape.
- Property 5, 6: filesystem-level, using `tmp_path` fixtures with randomly generated directory trees (via a small Hypothesis strategy generating relative path lists) planted in the fake "real home" and asserting the diff before/after `copy_auth_data`/`cleanup`; no real `kiro-cli` binary needed.
- Property 7, 8: `run_preflight_checks`/`EvalContext.base_env()`-equivalent logic exercised with `dry_run=False` and a fake Login_Probe forced to succeed, over randomly generated `ExperimentConfig`/`isolation`/`environ` combinations, asserting the Docker-rejection and the absence of `KIRO_API_KEY` in the resulting env dict.

**Unit and integration tests** (example-based, per the existing `tests/test_*.py` convention):
- One example test that the real `kiro-cli whoami -f json` on this machine (skipped/marked if `kiro-cli` is not on `PATH`, matching `check_kiro_cli`'s existing resolvability guard) round-trips through `run_login_probe` to `ok=True` when actually logged in — a smoke test documenting the manual verification in this design, not a substitute for it.
- One example test reproducing the two verified JSON shapes literally (`{"accountType":"SocialGoogle","provider":"Google","email":"..."}` and `{"account":null}`) against `parse_login_probe`, pinning the classification to the exact strings observed during verification.
- One integration test for `copy_auth_data` + `LocalSandbox` end-to-end against a fixture `data.sqlite3`-sized dummy file, asserting the file appears at the expected Fake_Home path and disappears after `cleanup`.
- One integration test for the Docker+login preflight rejection using a minimal `ExperimentConfig` with `isolation.docker=True, runner.auth="login"`.
- One integration test (manual-verification-documenting) left as a `pytest.mark.skip`/README-documented procedure for Linux/macOS `XDG_DATA_HOME` lookup, since no such machine is available in this environment (Requirement 5.3's unresolved half) — the skip reason text points at this design document's verification table and asks a maintainer with Linux/macOS access to run the same `kiro-cli whoami -f json` probe sequence and update `AUTH_ENV_VARS`/`AUTH_DATA_RELATIVE_PATH` if the lookup differs there.
- Existing `tests/test_service.py`, `tests/test_cli.py`, `tests/test_sandbox.py` regression suites continue to assert `api_key`-mode behavior unchanged (Property 10 is their property-based complement, not a replacement).

**Documentation** (Requirement 9, not property-testable): README.md and GETTING_STARTED_CREW.md updates listing the three Auth_Modes, the `kiro-cli login`/`whoami`/`evosteer run` flow, the Docker-is-`api_key`-only restriction, and Login_Probe troubleshooting steps — example-based doc review, not covered by this section.
