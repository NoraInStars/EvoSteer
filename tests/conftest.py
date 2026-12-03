import os

import pytest
from hypothesis import HealthCheck, settings

settings.register_profile(
    "dev", max_examples=20, deadline=None, suppress_health_check=[HealthCheck.too_slow]
)
settings.register_profile(
    "ci", max_examples=200, deadline=None, suppress_health_check=[HealthCheck.too_slow]
)
settings.load_profile(os.environ.get("HYPOTHESIS_PROFILE", "dev"))


def pytest_configure(config):
    config.addinivalue_line(
        "markers", "kiro: needs real kiro-cli and KIRO_API_KEY (skipped when unset)"
    )


def pytest_collection_modifyitems(config, items):
    if os.environ.get("KIRO_API_KEY"):
        return
    skip = pytest.mark.skip(reason="KIRO_API_KEY not set")
    for item in items:
        if "kiro" in item.keywords:
            item.add_marker(skip)
