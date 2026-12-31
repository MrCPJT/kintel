import json
import re
import shlex
import tomllib
from pathlib import Path

from kintel import cli

ROOT = Path(__file__).parents[1]
SKILL = (ROOT / "skills/catchup/SKILL.md").read_text(encoding="utf-8")
AGENT = (ROOT / "agents/claim-extractor.md").read_text(encoding="utf-8")


def test_the_manifests_agree_with_the_package():
    plugin, market = (json.loads((ROOT / f".claude-plugin/{n}.json").read_text()) for n in ("plugin", "marketplace"))
    package = tomllib.loads((ROOT / "pyproject.toml").read_text())["project"]
    assert all(plugin[field] == package[field] for field in ("name", "version", "description"))
    assert market["plugins"] == [{"name": "kintel", "source": "./", "description": plugin["description"]}]


def test_the_skill_runs_every_command_as_it_parses():
    commands = [shlex.split(line.replace("<slug>", "comp")) for line in re.findall(r"^kintel (.+)$", SKILL, re.M)]
    for command in commands:
        cli.parser().parse_args(command)
    offered = re.search(r"{(.+?)}", cli.parser().format_usage())[1].split(",")
    assert [command[0] for command in commands] == offered


def test_the_skill_names_the_plugins_agent():
    assert "kintel:claim-extractor" in SKILL
    assert "\nname: claim-extractor\n" in AGENT and "\ntools: Read, Write\n" in AGENT
