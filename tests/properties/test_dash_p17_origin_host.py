"""Property 17: Origin/Host checking accepts only the three loopback forms with the matching port.

**Validates: Requirements 18.6, 15.17**
"""

from hypothesis import given, settings, strategies as st

from evosteer.dashboard.control import check_origin_host

HOSTS = ("127.0.0.1", "localhost", "[::1]")
PORTS = st.integers(min_value=1, max_value=65535)


def _case(s: str, flips: list[bool]) -> str:
    return "".join(c.upper() if flips[i % len(flips)] else c for i, c in enumerate(s))


def _oracle(origins: list[str], hosts: list[str], port: int) -> bool:
    if len(origins) != 1 or len(hosts) != 1:
        return False
    o, hs = origins[0], hosts[0]
    for h in HOSTS:
        if o.lower() == f"http://{h}:{port}" and hs.lower() == f"{h}:{port}":
            return True
    return False


@st.composite
def _values(draw, port):
    """A candidate header value pool mixing valid, near-miss and hostile values."""
    h = draw(st.sampled_from(HOSTS))
    other_port = draw(PORTS.filter(lambda p: p != port))
    pool = [
        f"http://{h}:{port}",
        f"http://{h.upper()}:{port}",
        f"http://{h}:{other_port}",
        f"https://{h}:{port}",
        f"http://{h}",
        f"http://{h}:{port}/",
        f"http://evil.example:{port}",
        f"http://{h}.evil.example:{port}",
        f"http://0.0.0.0:{port}",
        "null",
        "",
        f"{h}:{port}",
        f"{h.upper()}:{port}",
        f"{h}:{other_port}",
        h,
        f"evil.example:{port}",
        f"{h}:{port}x",
        f"{h}:-{port}",
    ]
    return draw(st.lists(st.sampled_from(pool), max_size=3))


@st.composite
def _header_cases(draw):
    port = draw(PORTS)
    origins = draw(_values(port))
    hosts = draw(_values(port))
    name_o = draw(st.sampled_from(["Origin", "origin", "ORIGIN"]))
    name_h = draw(st.sampled_from(["Host", "host", "HOST"]))
    return port, origins, hosts, name_o, name_h


@settings(max_examples=300, deadline=None)
@given(_header_cases())
def test_check_origin_host_matches_oracle(case):
    port, origins, hosts, name_o, name_h = case
    headers = {}
    if origins:
        headers[name_o] = origins
    if hosts:
        headers[name_h] = hosts
    assert check_origin_host(headers, bound_port=port) == _oracle(origins, hosts, port)


@settings(max_examples=200, deadline=None)
@given(PORTS, st.sampled_from(HOSTS), st.lists(st.booleans(), min_size=1, max_size=8))
def test_valid_forms_accepted_case_insensitive_host(port, h, flips):
    headers = {
        "Origin": [f"http://{_case(h, flips)}:{port}"],
        "Host": [f"{_case(h, flips)}:{port}"],
    }
    assert check_origin_host(headers, bound_port=port) is True


@settings(max_examples=200, deadline=None)
@given(PORTS, st.sampled_from(HOSTS), st.sampled_from(HOSTS))
def test_mixed_loopback_forms_rejected(port, h1, h2):
    headers = {"Origin": [f"http://{h1}:{port}"], "Host": [f"{h2}:{port}"]}
    assert check_origin_host(headers, bound_port=port) == (h1 == h2)


@settings(max_examples=200, deadline=None)
@given(PORTS, PORTS, st.sampled_from(HOSTS))
def test_port_mismatch_rejected(port, bound, h):
    headers = {"Origin": [f"http://{h}:{port}"], "Host": [f"{h}:{port}"]}
    assert check_origin_host(headers, bound_port=bound) == (port == bound)


def test_missing_duplicate_and_null_rejected():
    ok_o, ok_h = "http://127.0.0.1:8501", "127.0.0.1:8501"
    assert check_origin_host({"Origin": [ok_o], "Host": [ok_h]}, bound_port=8501)
    assert not check_origin_host({"Host": [ok_h]}, bound_port=8501)
    assert not check_origin_host({"Origin": [ok_o]}, bound_port=8501)
    assert not check_origin_host({"Origin": [ok_o, ok_o], "Host": [ok_h]}, bound_port=8501)
    assert not check_origin_host({"Origin": [ok_o], "Host": [ok_h, ok_h]}, bound_port=8501)
    assert not check_origin_host({"Origin": ["null"], "Host": [ok_h]}, bound_port=8501)
