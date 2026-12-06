import re
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "reward"))

from wc_paced import ENVIRONMENT_VARIABLE, POLICIES_VARIABLE, term_fields

TRAIN = Path(__file__).resolve().parents[1]

UUID = re.compile(r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}")
SPEC = {"source": "whitecircle", "name": "memory_safety", "environment_id": "<placeholder>", "policies": ["<p>"]}


@pytest.mark.parametrize("name", ["whitecircle-rewards.yaml", "whitecircle-policies.json"])
def test_config_holds_no_account_id(name):
    assert not UUID.search((TRAIN / "configs" / name).read_text())


def test_ids_come_from_the_environment():
    environ = {ENVIRONMENT_VARIABLE: " env-1 ", POLICIES_VARIABLE: "p-1, p-2,"}
    fields = term_fields(SPEC, environ)
    assert fields["environment_id"] == "env-1"
    assert fields["policies"] == ["p-1", "p-2"]
    assert "source" not in fields and fields["name"] == "memory_safety"


@pytest.mark.parametrize("environ", [{}, {ENVIRONMENT_VARIABLE: "env-1"}, {POLICIES_VARIABLE: "p-1"}])
def test_missing_ids_stop_the_run(environ):
    with pytest.raises(SystemExit, match="WHITECIRCLE_"):
        term_fields(SPEC, environ)
