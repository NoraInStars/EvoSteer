"""Secret-leak test: KIRO_API_KEY must never reach disk or logs (Requirements 24.2, 24.3)."""
from __future__ import annotations

import json
import logging
from pathlib import Path

import yaml

from evosteer import cli
from evosteer.runner import FakeOutcome, FakeRunner
from evosteer.util import SECRET_MASK

ROOT = Path(__file__).resolve().parents[2]
# Distinctive value with JSON-special characters (quote, backslash).
SECRET = 'sk-LEAKCHECK-9f3a"q\\uote-7c1d'
SECRET_ESCAPED = json.dumps(SECRET)[1:-1]


def _echo_runner() -> FakeRunner:
    def script(workdir: Path, prompt: str, agent: str) -> FakeOutcome:
        return FakeOutcome(
            stdout=f"[echo] key is {SECRET}\n", stderr=f"[echo-err] key is {SECRET}\n", code=0
        )

    return FakeRunner(script)


def _leaky_mutator_runner() -> FakeRunner:
    def script(workdir: Path, prompt: str, agent: str) -> FakeOutcome:
        payload = {
            "rules": [
                {"text": f"Never print {SECRET} anywhere", "keep_id": None},
                {"text": "Keep tests green", "keep_id": None},
            ],
            "rationale": f"because {SECRET} was seen",
        }
        return FakeOutcome(
            stdout=f"Sure, using {SECRET} as requested.\n{json.dumps(payload)}\n",
            stderr=f"mutator stderr {SECRET}\n",
            code=0,
        )

    return FakeRunner(script)


def test_secret_never_persisted_or_logged(tmp_path, monkeypatch, capsys, caplog):
    monkeypatch.setenv("KIRO_API_KEY", SECRET)
    monkeypatch.setattr(cli, "make_dry_runner", _echo_runner)
    monkeypatch.setattr(cli, "make_dry_mutator_runner", _leaky_mutator_runner)
    caplog.set_level(logging.DEBUG)

    raw = yaml.safe_load((ROOT / "experiment.yaml").read_text(encoding="utf-8"))
    raw.update(
        name="leak", tasks_dir=str(ROOT / "tasks"), pool_path=str(ROOT / "rules.yaml"),
        generations=2, p_llm=1.0,
    )
    cfg_file = tmp_path / "experiment.yaml"
    cfg_file.write_text(yaml.safe_dump(raw), encoding="utf-8")
    runs = tmp_path / "runs"
    base = ["--runs-dir", str(runs)]

    assert cli.main([*base, "init", "leak", "--config", str(cfg_file)]) == 0
    assert cli.main([*base, "run", "leak", "--dry-run"]) == 0
    assert cli.main([*base, "eval-heldout", "leak", "--dry-run", "--repeats", "1"]) == 0
    assert cli.main([*base, "report", "leak"]) == 0

    run_dir = runs / "leak"
    files = [p for p in run_dir.rglob("*") if p.is_file()]
    assert files
    needles = (SECRET.encode(), SECRET_ESCAPED.encode())
    offenders = [str(p) for p in files if any(n in p.read_bytes() for n in needles)]
    assert not offenders, f"secret leaked into: {offenders}"

    # The leaky mutator rule was adopted, so the persisted pool/population hold the mask.
    assert any(
        SECRET_MASK.encode() in p.read_bytes() for p in files if p.name == "population.json"
    )

    # Sanity: the secret really was echoed and got masked in transcripts.
    transcripts = [p for p in files if "transcripts" in p.parts]
    assert transcripts
    assert any(SECRET_MASK.encode() in p.read_bytes() for p in transcripts)

    out, err = capsys.readouterr()
    logged = "\n".join(r.getMessage() for r in caplog.records)
    for stream in (out, err, logged):
        assert SECRET not in stream
        assert SECRET_ESCAPED not in stream
