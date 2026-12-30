@AGENTS.md

## Claude Code

Use `--client claude` for Claude Code. Preview the project configuration with
`uv run --frozen contextlink --space demo config --client claude --project . --capture`.
This prints fragments for `.mcp.json` and `.claude/settings.local.json` without installing them.
When testing capture, verify a synthetic message through `resume` and `read_event`.
A connected MCP server can still have capture disabled.
