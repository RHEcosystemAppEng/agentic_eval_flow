# Third-party runtime dependencies

Agentic Eval Flow invokes Agent Eval Harness and Harbor as external dependencies.
AEH is installed from its complete pinned upstream source distribution with a
[judge compatibility patch](abevalflow/execution/aeh-v1.73.0-judge.patch). The application
package carries that patch for the runtime installer.

The application owns an opt-in Python TLS compatibility hook, used only for
isolated AEH processes and trial images when insecure TLS is explicitly selected.
It configures HTTP transports without modifying the upstream source checkout.

Tier 1 installs Cisco AI Skill Scanner and harness-eval as unmodified Python
dependencies. Their versions are declared in `pyproject.toml` and resolved in
`uv.lock`; their license files remain in the installed distributions.

AEH and Harbor are licensed under Apache-2.0. The trial image also installs the
fixture-backed generic MCP mock server from its pinned upstream repository; its
license is retained in that installation. Each runtime dependency retains its own
license and distribution files.
