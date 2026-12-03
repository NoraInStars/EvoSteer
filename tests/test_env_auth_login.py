"""Property 8: KIRO_API_KEY is absent from the subprocess environment in login mode."""

from pathlib import Path
from random import Random

from hypothesis import given, settings, strategies as st

from evosteer.evaluate import BudgetGuard, EvalContext, build_base_env
from evosteer.genome import Genome, GenomeLimits, RulePool
from evosteer.mutator import LlmMutator
from evosteer.sandbox import IsolationConfig, LocalSandbox, Workspace

KEY = "KIRO_API_KEY"
_names = st.sampled_from([KEY, "PATH", "SYSTEMROOT", "TEMP", "LOCALAPPDATA", "APPDATA", "FOO", "BAR"])
_values = st.text(min_size=0, max_size=12)

environs = st.dictionaries(_names, _values, max_size=8).flatmap(
    lambda d: st.just(d) if KEY in d else st.sampled_from([d, {**d, KEY: "secret"}])
)
passthroughs = st.lists(_names, max_size=8)


class _Stop(Exception):
    pass


class _CaptureRunner:
    def __init__(self):
        self.env = None

    def run(self, workdir, prompt, agent=None, timeout=None, env=None, prefix=()):
        self.env = env
        raise _Stop


# Feature: kiro-cli-login-auth, Property 8: KIRO_API_KEY is absent in login mode
# **Validates: Requirements 4.7**
@settings(max_examples=100, deadline=None)
@given(environ=environs, passthrough=passthroughs)
def test_build_base_env_login_has_no_api_key(environ, passthrough):
    assert KEY not in build_base_env("login", passthrough, environ)


# Feature: kiro-cli-login-auth, Property 8: KIRO_API_KEY is absent in login mode
# **Validates: Requirements 4.7**
@settings(max_examples=100, deadline=None)
@given(environ=environs, passthrough=passthroughs, isolate=st.booleans())
def test_eval_context_and_sandbox_env_login_has_no_api_key(environ, passthrough, isolate):
    ctx = EvalContext(
        pool=None, sandbox=None, runner=None, cache=None, budget=None,
        gen_dir=Path("."), evaluated_agent={},
        env_passthrough=tuple(passthrough), environ=environ, auth_mode="login",
    )
    base = ctx.base_env()
    assert KEY not in base
    sb = LocalSandbox(IsolationConfig(isolate_home=isolate))
    ws = Workspace(root=Path("ws"), home=Path("home") if isolate else None)
    assert KEY not in sb.env(ws, base)


# Feature: kiro-cli-login-auth, Property 8: KIRO_API_KEY is absent in login mode
# **Validates: Requirements 4.7**
@settings(max_examples=100, deadline=None)
@given(environ=environs, passthrough=passthroughs)
def test_llm_mutator_login_env_has_no_api_key(environ, passthrough):
    runner = _CaptureRunner()
    m = LlmMutator(
        runner, BudgetGuard(max_runs=100), GenomeLimits(), {"name": "mutator"},
        Path("gen"), env_passthrough=tuple(passthrough), environ=environ, auth_mode="login",
    )
    try:
        m._run(Genome(rule_ids=(), origin="init"), RulePool({}), Random(0), ())
    except _Stop:
        pass
    assert runner.env is not None
    assert KEY not in runner.env
