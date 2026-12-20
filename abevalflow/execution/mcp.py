"""Translate case fixtures into Harbor stdio declarations without rewriting plugin files."""

import json
import shutil
from pathlib import Path


def fixture_servers(cases: Path, plugins: list[Path]) -> list[str]:
    """Check fixture names against the pack, ignoring real commands, URLs and credentials."""
    names = {path.parent.name for path in cases.glob("*/mock-mcps/*/fixture.json") if path.is_file()}
    declared = set()
    for root in plugins:
        pack = root
        # AEH resolves plugin_dirs before launching Harbor. A control needs an
        # empty skill root, while its tool names come from the sibling pack.
        if root.name.endswith("-mcp-only") and not (root / "mcps.json").exists():
            pack = root.with_name(root.name.removesuffix("-mcp-only"))
            if (pack / "mcps.json").is_file():
                root.mkdir(exist_ok=True)
        manifest = pack / "mcps.json"
        if names and manifest.is_file():
            declared.update(json.loads(manifest.read_text()).get("mcpServers", {}))
    if missing := names - declared:
        raise ValueError(f"MCP mocks have no pack declaration: {sorted(missing)}")
    return sorted(names)


def stage_fixture_servers(env: Path, case: Path, schemas: Path, names: list[str], workdir: str) -> list[dict]:
    """Provide the same tools to every case with isolated per-case fixture state."""
    servers = []
    for name in names:
        schema = Path("mcp-servers") / name / "schema.json"
        fixture = Path("mock-mcps") / name / "fixture.json"
        (env / schema).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(schemas / name / "schema.json", env / schema)
        (env / fixture).parent.mkdir(parents=True, exist_ok=True)
        if (case / fixture).is_file():
            shutil.copy2(case / fixture, env / fixture)
        else:
            # A case with no calls to this server uses its schema's outputExample.
            (env / fixture).write_text('{"sequence": []}\n')
        servers.append(
            {
                "name": name,
                "transport": "stdio",
                "command": "python3",
                "args": [
                    "/opt/mock-mcp/src/server.py",
                    "--schema",
                    f"{workdir}/{schema}",
                    "--fixtures",
                    f"{workdir}/{fixture}",
                    "--strategy",
                    "fixtures",
                    "--transport",
                    "stdio",
                ],
            }
        )
    return servers
