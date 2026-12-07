# Native interaction (Claude Code) and terminal fallback

Load only when the task involves the KUWAKEN native MCP tools or a Gate decision inside Claude Code.

- **Default and fallback:** the trusted terminal (`kuwaken mission ...`, typed confirmation). It is always available and is the supported path for real missions.
- **Native tools (`kuwaken_gate1_propose`, `kuwaken_gate1_grant`, `kuwaken_gate2_propose`, `kuwaken_gate2_accept`):** fixture-only. Outside an authorized fixture every call is refused with `NATIVE_FIXTURE_ONLY` and records nothing. Do not try to work around the refusal; continue in the terminal.
- **Setup:** `kuwaken init --target claude-code` writes a project-local `.mcp.json` only when absent. Claude Code asks once to approve the project server. An existing `.mcp.json` is never edited; add the `kuwaken` server by hand if you want it.
- **Order:** propose, tell the owner in plain words what is proposed (state, scope, decision needed; routine summaries stay under 100 words), let the owner decide at the prompt, then continue. Offer technical evidence only on request.
- **Limits:** approval inside the provider is policy-only, not proof of human approval; the adapter cannot verify what was displayed. See `docs/DELIVERY_EXECUTOR.md`.
