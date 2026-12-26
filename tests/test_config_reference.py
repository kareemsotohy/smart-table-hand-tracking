"""docs/config-reference.md documents every config key, with the right defaults."""

import re
from dataclasses import MISSING, fields
from pathlib import Path

import yaml

from config import OPTIONAL, Config, load_config

ROOT = Path(__file__).resolve().parent.parent
DOC = ROOT / "docs" / "config-reference.md"
ROW = re.compile(r"^\|\s*`([a-z_]+)`\s*\|([^|]*)\|([^|]*)\|")


def documented():
    """{key: default column text} for every table row of the reference."""
    rows = {}
    for line in DOC.read_text(encoding="utf-8").splitlines():
        m = ROW.match(line)
        if m:
            assert m.group(1) not in rows, f"{m.group(1)} is documented twice"
            rows[m.group(1)] = m.group(3).strip()
    return rows


def test_every_key_is_documented_and_no_other():
    keys = {f.name for f in fields(Config)}
    rows = documented()
    assert sorted(keys - set(rows)) == [], "undocumented config keys"
    assert sorted(set(rows) - keys) == [], "documented keys the loader does not know"


def test_required_and_optional_match_the_loader():
    rows = documented()
    for f in fields(Config):
        required = f.default is MISSING
        assert rows[f.name].startswith("required") == required, f.name


def test_defaults_match_the_loader():
    rows = documented()
    for key, default in OPTIONAL.items():
        text = re.sub(r"[`\s]", "", rows[key])
        value = yaml.safe_load(text.replace(",", ", ").replace(":", ": "))
        if key == "roi":
            assert tuple(value[k] for k in "xywh") == tuple(default), key
        else:
            assert value == default, f"{key}: documented {text!r}, loader {default!r}"


def test_shipped_values_of_required_keys_match_config_yaml():
    shipped = yaml.safe_load((ROOT / "config.yaml").read_text(encoding="utf-8"))
    rows = documented()
    for f in fields(Config):
        if f.default is MISSING:
            m = re.search(r"shipped: `([^`]*)`", rows[f.name])
            assert m, f.name
            assert yaml.safe_load(m.group(1)) == shipped[f.name], f.name


def test_shipped_config_loads_and_sets_only_known_keys():
    load_config(ROOT / "config.yaml")
