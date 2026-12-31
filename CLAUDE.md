@AGENTS.md

## Claude Code

Use `--client claude` for Claude Code. Preview the manual-save configuration with
`uv run --frozen contextlink --space demo config --client claude --project . --manual-save`.
This prints the `.mcp.json` fragment. Honor the user's save policy across sessions.
For synthetic capture tests, replace `--manual-save` with `--capture --topic demo`.
Check the generated hooks in a temporary project with `resume` and `read_event`.
Leave live settings and private transcripts untouched unless explicitly requested.
