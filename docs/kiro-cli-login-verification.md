# kiro-cli login: manual verification procedure

Records how EvoSteer's `runner.auth = "login"` mode was checked against a real `kiro-cli`
(Requirements 5.1, 5.2, 5.3). Do not paste the `email` field of `whoami` output anywhere.
Replace it with `<redacted>` in any notes.

## Procedure (Windows, verified)

Run each command with a minimal environment (only `PATH`, `SYSTEMROOT`, `TEMP`, `TMP`
plus the variables under test) and a fresh temporary directory as the working directory.

1. Chat under an empty home:

   ```bash
   d=$(mktemp -d); cd "$d"
   HOME="$d" USERPROFILE="$d" kiro-cli chat --no-interactive "say hi"
   ```

   Result: exit 1, stderr `error: home directory not found`. Re-run while implementing task 10.1; same as design.md finding 2.
2. Login probe, logged in (normal home): `kiro-cli whoami -f json`
   - exit 0, stdout `{"accountType":"...","provider":"...","email":"<redacted>"}`
3. Login probe, logged out (home contains `AppData\Local` and `AppData\Roaming`, no session):
   - exit 1, stdout `{"account":null}`
4. Copy `data.sqlite3` to `<fake home>\AppData\Local\kiro-cli\data.sqlite3` and re-run
   `whoami -f json` with `HOME`/`USERPROFILE` set to the fake home: exit 0, logged-in JSON.

## Windows results (from design.md)

| HOME | USERPROFILE | LOCALAPPDATA/APPDATA | Result |
|---|---|---|---|
| unset | real value | unset | exit 0, logged-in JSON |
| fake empty dir | fake empty dir (same path) | unset | exit 1, stderr `error: home directory not found` |
| fake dir with `AppData\Local` and `AppData\Roaming` subfolders | same fake dir | unset | exit 1, stdout `{"account":null}` (logged-out shape) |
| fake dir with `AppData\Local\kiro-cli\data.sqlite3` copied in (plus the two empty `AppData` subfolders) | same fake dir | unset | exit 0, logged-in JSON |
| fake dir as above | same fake dir | real `LOCALAPPDATA`/`APPDATA` also set | exit 0, logged-in JSON (redundant) |

Environment variables kiro-cli needs to find the Login_Session on Windows (Requirement 5.3):
`USERPROFILE`/`HOME` pointing at a directory that contains
`AppData\Local\kiro-cli\data.sqlite3`. `LOCALAPPDATA`/`APPDATA` pass-through does not help
when `USERPROFILE` is a fake home, so the sandbox copies the file instead.

## Linux / macOS: UNVERIFIED

The `XDG_DATA_HOME`-based session lookup assumed in the requirements is **not verified**.
No Linux/macOS machine was available. A maintainer with access should:

1. Log in: `kiro-cli login`; confirm `kiro-cli whoami -f json` exits 0 (do not record the email).
2. Find the session file (expected `${XDG_DATA_HOME:-$HOME/.local/share}/kiro-cli/data.sqlite3`
   on Linux, `~/Library/Application Support/kiro-cli/data.sqlite3` on macOS).
3. Run `d=$(mktemp -d); HOME="$d" kiro-cli whoami -f json` and note exit code and stdout
   (expected logged out, or a "home directory not found" style error).
4. Run again with `HOME="$d" XDG_DATA_HOME=<real data dir>` and note whether it is logged in.
5. Copy the session file into the layout from step 2 under `$d` and re-run; note the result.
6. Run `HOME="$d" kiro-cli chat --no-interactive "say hi"` for each case and record exit codes.
7. Record which variables were required, update `AUTH_ENV_VARS`'s comment in
   `evosteer/runner.py` and the path used by `copy_auth_data`, then remove the skip in
   `tests/test_login_smoke.py::test_unix_session_lookup`.

## Smoke test

`pytest tests/test_login_smoke.py` runs `run_login_probe` against the real binary. It is
skipped when `kiro-cli` is not on PATH and does not require being logged in.
