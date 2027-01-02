import tomllib
from pathlib import Path

_config_file = Path(__file__).parent.parent / "pyproject.toml"
with _config_file.open("rb") as f:
    _config = tomllib.load(f)

_tool_config = _config["tool"]["config"]

FLASK_PORT = _tool_config["flask_port"]
