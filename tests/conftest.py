import importlib.util
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
SKILLS = ROOT / "skills"
sys.path.insert(0, str(ROOT / "tests" / "fixtures"))
import make_fixtures  # noqa: E402


def load_script(skill: str, script: str):
    """Import a skill script as a module (scripts are standalone files, not a package)."""
    path = SKILLS / skill / "scripts" / script
    name = f"{skill.replace('-', '_')}__{path.stem}"
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


def run_script(skill: str, script: str, *args, cwd=None, env=None, stdin=None):
    import os
    return subprocess.run([sys.executable, str(SKILLS / skill / "scripts" / script), *map(str, args)],
                          capture_output=True, text=True, cwd=cwd, input=stdin,
                          env={**os.environ, **(env or {})})


@pytest.fixture(scope="session")
def data(tmp_path_factory):
    d = tmp_path_factory.mktemp("sample-data")
    paths = make_fixtures.build(d)
    paths["db"] = make_fixtures.build_duckdb(d)
    paths["query_history"] = make_fixtures.build_query_history(d)
    paths["planted"] = make_fixtures.PLANTED
    paths["qh_planted"] = make_fixtures.QH_PLANTED
    return paths
