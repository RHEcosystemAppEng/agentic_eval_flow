"""Harbor owns injection. The adapter supplies only fixture-backed stdio servers."""

import json

import pytest

from abevalflow.execution.mcp import fixture_servers, stage_fixture_servers


@pytest.fixture
def pack(tmp_path):
    root = tmp_path / "pack"
    root.mkdir()
    manifest = {
        "fixture": {"url": "https://unused.invalid", "headers": {"X": "$TOKEN"}},
        "unused": {"command": "never-execute"},
    }
    (root / "mcps.json").write_text(json.dumps({"mcpServers": manifest}))
    return root


@pytest.mark.parametrize("control", [True, False])
def test_mock_declarations_are_isolated_and_repeatable(tmp_path, pack, control):
    cases = tmp_path / "cases"
    plugin = tmp_path / "pack-mcp-only" if control else pack
    original = (pack / "mcps.json").read_bytes()
    source = cases / "one/mock-mcps/fixture/fixture.json"
    source.parent.mkdir(parents=True)
    source.write_text('{"sequence": [{"tool": "lookup"}]}')
    schema = tmp_path / "schemas/fixture/schema.json"
    schema.parent.mkdir(parents=True)
    schema.write_text("{}")
    for case in ("one", "two"):
        names = fixture_servers(cases, [plugin])
        assert names == ["fixture"]
        env = tmp_path / case
        (entry,) = stage_fixture_servers(env, cases / case, schema.parent.parent, names, "/project")
        assert entry["name"] == "fixture"
        assert entry["transport"] == "stdio" and entry["command"] == "python3"
        assert entry["args"][0] == "/opt/mock-mcp/src/server.py"
        assert "/project/mock-mcps/fixture/fixture.json" in entry["args"]
        assert "TOKEN" not in str(entry) and "unused" not in str(entry)
        assert (env / "mcp-servers/fixture/schema.json").read_text() == "{}"
        fixture = json.loads((env / "mock-mcps/fixture/fixture.json").read_text())
        assert fixture["sequence"] == ([{"tool": "lookup"}] if case == "one" else [])
    assert (pack / "mcps.json").read_bytes() == original
    assert not (pack / "mcps.real.json").exists()
    if control:
        assert plugin.is_dir() and not list(plugin.iterdir())


def test_unknown_fixture_or_missing_schema_fails_closed(tmp_path, pack):
    cases = tmp_path / "cases"
    source = cases / "one/mock-mcps/unknown/fixture.json"
    source.parent.mkdir(parents=True)
    source.touch()
    with pytest.raises(ValueError, match="unknown"):
        fixture_servers(cases, [pack])
    with pytest.raises(FileNotFoundError, match="schema.json"):
        stage_fixture_servers(tmp_path / "env", cases / "one", tmp_path / "schemas", ["fixture"], "/workspace")


def test_no_mock_never_loads_live_server(tmp_path, pack):
    assert fixture_servers(tmp_path, [pack]) == []
    assert stage_fixture_servers(tmp_path, tmp_path, tmp_path, [], "/workspace") == []
