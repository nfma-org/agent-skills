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
