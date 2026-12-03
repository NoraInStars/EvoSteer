import dataclasses

import pytest
import yaml

from evosteer import config as cfgmod
from evosteer.config import (
    ConfigError, EXIT_CONFIG_ERROR, EXIT_PREFLIGHT, build_hand_written_genome,
    config_to_dict, default_evaluated_agent, default_mutator_agent, load_config, parse_config,
)
from evosteer.genome import load_pool
from evosteer.tasks import load_task


def make_task(root, split="train"):
    (root / "repo_template").mkdir(parents=True)
    (root / "tests").mkdir()
    (root / "prompt.md").write_text("do it", encoding="utf-8")
    (root / "repo_template" / "a.py").write_text("x = 1\n")
    (root / "tests" / "test_a.py").write_text("def test_a(): pass\n")
    (root / "task.yaml").write_text(f"split: {split}\n")


@pytest.fixture
def env(tmp_path):
    (tmp_path / "rules.yaml").write_text(yaml.safe_dump([
        {"id": "r1", "text": "Write tests first.", "category": "a"},
        {"id": "r2", "text": "Keep functions small.", "category": "b"},
        {"id": "r3", "text": "Run the code before finishing.", "category": "c"},
    ]))
    make_task(tmp_path / "tasks" / "t_train", "train")
    make_task(tmp_path / "tasks" / "t_held", "heldout")
    return tmp_path


def parse(env, **over):
    raw = {"name": "exp", **over}
    return parse_config(raw, env)


def errors_of(env, **over):
    with pytest.raises(ConfigError) as ei:
        parse(env, **over)
    return ei.value


def test_defaults_applied(env):
    c = parse(env)
    assert (c.seed, c.population_size, c.elite_k, c.generations) == (0, 8, 3, 6)
    assert (c.repeats, c.heldout_repeats, c.p_crossover, c.p_llm) == (1, 3, 0.7, 0.3)
    assert c.tournament_size == 2 and c.budget_max_runs == 300 and c.budget_max_credits is None
    assert c.tasks_dir == env / "tasks" and c.pool_path == env / "rules.yaml"
    assert c.evaluated_agent == default_evaluated_agent()
    assert c.mutator_agent == default_mutator_agent()
    assert c.runner.engine_flag == "--v3" and c.hand_written == ()
    assert c.eval.repeats == c.repeats and c.eval.elite_k == c.elite_k
    assert config_to_dict(c)["population_size"] == 8


def test_load_config_from_file(env):
    p = env / "experiment.yaml"
    p.write_text("name: exp\nseed: 5\n")
    assert load_config(p).seed == 5


def test_load_config_unparseable_and_missing(tmp_path):
    with pytest.raises(ConfigError):
        load_config(tmp_path / "nope.yaml")
    bad = tmp_path / "bad.yaml"
    bad.write_text("a: [unclosed")
    with pytest.raises(ConfigError):
        load_config(bad)


def test_all_bound_violations_reported_in_one_error(env):
    e = errors_of(
        env, population_size=1, elite_k=5, p_llm=1.5, p_crossover=-0.1, repeats=0,
        budget_max_runs=0, budget_max_credits=0,
    )
    joined = "\n".join(e.errors)
    for key in ("population_size", "elite_k", "p_llm", "p_crossover", "repeats",
                "budget_max_runs", "budget_max_credits"):
        assert key in joined, key
    assert e.exit_code == EXIT_CONFIG_ERROR
    assert len(e.errors) >= 7


def test_elite_k_must_be_below_population(env):
    assert any("elite_k" in m for m in errors_of(env, population_size=4, elite_k=4).errors)
    assert parse(env, population_size=4, elite_k=3).elite_k == 3


def test_wrong_types_named(env):
    e = errors_of(env, population_size="8", p_llm="x", seed=1.5)
    joined = "\n".join(e.errors)
    assert "population_size" in joined and "p_llm" in joined and "seed" in joined


def test_runner_and_eval_checks(env):
    e = errors_of(
        env,
        runner={"engine_flag": " ", "output_format": "xml", "credit_regex": "("},
        eval={"workers": 0, "max_retries": 11, "backoff_s": -1},
    )
    joined = "\n".join(e.errors)
    for key in ("runner.engine_flag", "runner.output_format", "runner.credit_regex",
                "eval.workers", "eval.max_retries", "eval.backoff_s"):
        assert key in joined, key


def test_unknown_section_field(env):
    assert any("runner.bogus" in m for m in errors_of(env, runner={"bogus": 1}).errors)


def test_evaluated_agent_tools_checks(env):
    agent = default_evaluated_agent()
    del agent["tools"]
    assert any("evaluated_agent.tools" in m for m in errors_of(env, evaluated_agent=agent).errors)
    agent = default_evaluated_agent()
    agent["tools"] = "*"
    assert any("evaluated_agent.tools" in m for m in errors_of(env, evaluated_agent=agent).errors)
    agent = default_evaluated_agent()
    agent["resources"] = []
    assert any("evaluated_agent.resources" in m for m in errors_of(env, evaluated_agent=agent).errors)


def test_mutator_must_be_read_only(env):
    agent = default_mutator_agent()
    agent["tools"] = ["read", "write"]
    agent["allowedTools"] = ["shell"]
    e = errors_of(env, mutator_agent=agent)
    joined = "\n".join(e.errors)
    assert "mutator_agent.tools" in joined and "'write'" in joined
    assert "mutator_agent.allowedTools" in joined and "'shell'" in joined
    agent = default_mutator_agent()
    del agent["tools"]
    assert any("mutator_agent.tools" in m for m in errors_of(env, mutator_agent=agent).errors)


def test_train_heldout_overlap(env, monkeypatch):
    train = load_task(env / "tasks" / "t_train")
    held = dataclasses.replace(load_task(env / "tasks" / "t_held"), id=train.id)
    monkeypatch.setattr(cfgmod, "load_tasks", lambda d: [train, held])
    e = errors_of(env)
    assert any("both train and heldout" in m and train.id in m for m in e.errors)


def test_no_train_task_and_missing_dir(env):
    import shutil
    shutil.rmtree(env / "tasks" / "t_train")
    assert any("no train task" in m for m in errors_of(env).errors)
    assert any("does not exist" in m for m in errors_of(env, tasks_dir="nowhere").errors)


def test_missing_pool_reported(env):
    (env / "rules.yaml").unlink()
    assert any(m.startswith("pool_path") for m in errors_of(env).errors)


def test_hand_written_valid_and_genome(env):
    c = parse(env, hand_written=["r2", "r1"])
    g = build_hand_written_genome(c, load_pool(c.pool_path))
    assert g.rule_ids == ("r2", "r1") and g.origin == "init"


def test_hand_written_unknown_id(env):
    e = errors_of(env, hand_written=["r1", "zzz"])
    assert any("hand_written" in m and "'zzz'" in m for m in e.errors)


def test_hand_written_violates_limits(env):
    e = errors_of(env, hand_written=["r1", "r1"])
    assert any(m.startswith("hand_written") for m in e.errors)
    e = errors_of(env, hand_written=["r1", "r2", "r3"], limits={"max_rules": 2})
    assert any(m.startswith("hand_written") for m in e.errors)


def test_hand_written_wrong_shape(env):
    assert any("hand_written" in m for m in errors_of(env, hand_written="r1").errors)


def test_build_hand_written_genome_errors(env):
    c = parse(env, hand_written=["r1"])
    pool = load_pool(c.pool_path)
    bad = dataclasses.replace(c, hand_written=("nope",))
    with pytest.raises(ConfigError):
        build_hand_written_genome(bad, pool)


@pytest.mark.parametrize("key", ["KIRO_API_KEY", "kiro_api_key"])
def test_api_key_in_config_rejected_with_exit_3(env, key):
    secret = "sk-very-secret"
    with pytest.raises(ConfigError) as ei:
        parse_config({"name": "exp", key: secret}, env)
    assert ei.value.exit_code == EXIT_PREFLIGHT == 3
    assert secret not in str(ei.value)


def test_non_mapping_root():
    with pytest.raises(ConfigError):
        parse_config([1, 2])


def test_check_files_false_skips_file_checks(tmp_path):
    c = parse_config({"name": "exp"}, tmp_path, check_files=False)
    assert c.name == "exp"
