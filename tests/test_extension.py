"""The Claude Desktop extension describes the same project as pyproject.toml."""
import json
import tomllib
from pathlib import Path

ROOT = Path(__file__).parent.parent


def test_the_manifest_matches_the_project():
    manifest = json.loads((ROOT / "manifest.json").read_text(encoding="utf-8"))
    project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]

    assert manifest["name"] == project["name"]
    assert manifest["version"] == project["version"]
    assert (ROOT / manifest["server"]["entry_point"]).is_file()
