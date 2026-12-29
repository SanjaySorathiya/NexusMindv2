"""LiteLLM reads its env vars on import, so they must be set before anything imports it."""

import os
import subprocess
import sys

import pytest

# Runs in a new process: here, conftest has already set the vars and litellm is loaded.
SCRIPT = """
import importlib, os, sys

class Spy:
    def find_spec(self, name, path=None, target=None):
        if name == "litellm":
            print(os.environ.get("LITELLM_MODE"), os.environ.get("LITELLM_LOCAL_MODEL_COST_MAP"))
            print(os.environ.get("NEMO_GUARDRAILS_NO_USAGE_STATS"))
            sys.stdout.flush()
            os._exit(0)

sys.meta_path.insert(0, Spy())
importlib.import_module(sys.argv[1])
"""


@pytest.mark.parametrize("module", ["nexusmind.api.app", "nexusmind.worker.main"])
def test_env_is_set_before_litellm_is_imported(module: str) -> None:
    env = {key: value for key, value in os.environ.items() if not key.startswith("LITELLM_")}
    result = subprocess.run(  # noqa: S603
        [sys.executable, "-c", SCRIPT, module], env=env, capture_output=True, text=True, timeout=60
    )
    assert result.stdout.split() == ["PRODUCTION", "True", "1"], result.stderr
