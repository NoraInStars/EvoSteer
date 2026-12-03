"""Property 20: Prompt is passed as one final argument.

**Validates: Requirements 6.1, 6.2**
"""

from __future__ import annotations

from hypothesis import assume, given, strategies as st

from evosteer.runner import RunnerConfig, build_command

_arg = st.text(
    alphabet=st.characters(blacklist_categories=("Cs",), blacklist_characters="\x00"),
    min_size=1,
    max_size=12,
)

configs = st.builds(
    RunnerConfig,
    binary=_arg,
    engine_flag=_arg,
    agent_flag=_arg,
    model_flag=_arg,
    model=st.one_of(st.none(), _arg),
    trust_flags=st.lists(_arg, max_size=3).map(tuple),
    output_format=st.sampled_from(["text", "stream-json"]),
    extra_args=st.lists(_arg, max_size=3).map(tuple),
)

_tricky = st.sampled_from(
    [
        "--help",
        "--model x",
        "-h",
        "--",
        "--agent",
        "; rm -rf /",
        "$(whoami) `id` | cat & echo > f",
        "it's \"quoted\" \\ back",
        "line1\nline2\r\n\ttabbed",
        " leading and trailing ",
        "%PATH% ${HOME} *?[a-z]",
    ]
)
prompts = st.one_of(
    _tricky,
    st.text(alphabet=st.characters(blacklist_categories=("Cs",)), min_size=1, max_size=200),
    st.builds(lambda a, b: a + b, _tricky, st.text(max_size=20)),
).filter(bool)


@given(cfg=configs, agent=_arg, prompt=prompts)
def test_prompt_is_single_final_argument(cfg, agent, prompt):
    cmd = build_command(cfg, agent, prompt)
    assert cmd[-1] == prompt
    assert cmd[:4] == [cfg.binary, "chat", cfg.engine_flag, "--no-interactive"]
    # The prompt is appended unmodified, so the rest of the command is independent of it.
    head = build_command(cfg, agent, "\x00sentinel")[:-1]
    assert cmd[:-1] == head
    # Exactly once, unless the prompt text coincides with one of the other arguments.
    assume(prompt not in head)
    assert cmd.count(prompt) == 1
