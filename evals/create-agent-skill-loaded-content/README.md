# Codex skill-loading prompts

Use [revision 3](codex-trigger-v3/) for new Codex trigger runs. It permits
native project skill reads without naming a skill. Revision 2 limited reads
to the fixtures, which excluded the installed skill.

The eight UTF-8 files pair each task in [the runner pack](runner-pack.json)
with the revised boundary. Each file already contains the full prompt and a
final newline. Verify the files from the repository root before a run.

```sh
(cd evals/create-agent-skill-loaded-content/codex-trigger-v3 && shasum -a 256 -c SHA256SUMS)
```

For each case, send `<case-id>/positive.txt` and `<case-id>/near-miss.txt`
verbatim in separate fresh sessions. Keep the prompts and traces outside
the workspace. Expose only the installed skill and that case's fixtures.
Verify read access to both and block writes, outside data reads, MCP and
command networking before submitting any prompt.

Record `codex-trigger-v3` and each prompt digest with the new private traces.
Keep the August revision 2 evidence separate. This prompt revision leaves
the shared case pack, sealed key binding and harness qualifications unchanged.

## Claude Code qualification

Claude Code used the eight frozen August revision 2 prompts. Its
[recorded arguments](../harnesses.json) limit file tools to fixtures and
permit native skill invocation without specifying a skill. The host policy
is part of this qualification. One positive missed without it, and two
near-misses read the skill file directly with the Codex revision 3 prompts.

The December run used Claude Code 2.1.339 with a minimal environment.
It set `ENABLE_CLAUDEAI_MCP_SERVERS=false`, `CLAUDE_CODE_DISABLE_AUTO_MEMORY=1`,
`CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC=1` and `DISABLE_AUTOUPDATER=1`.
Check each startup record for Plan mode, Fast off, an empty MCP inventory
and exactly `Skill`, `Read`, `Glob` and `Grep`. Review all file calls against
the fixture root. Require the exact installed base directory and matching
skill body for a positive. A near-miss must never access the skill.
Run the same positive prompts in separate workspaces without the skill
for the no-install controls. These checks establish load behavior only.
