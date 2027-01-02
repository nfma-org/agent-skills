#!/bin/zsh

set -eu

guard_file=${AGENT_SKILLS_AGY_GUARD_FILE:-/private/tmp/agent-skills-antigravity-evaluation-${UID}.guard}
launcher_path=${0:A}
local_root=${launcher_path:h:h}
real_binary=${AGENT_SKILLS_AGY_REAL_BINARY:-${local_root}/libexec/agy-real}

if [[ -e $guard_file || -L $guard_file ]]; then
  if [[ ! -f $guard_file || -L $guard_file ]]; then
    print -u2 "Antigravity launch blocked: invalid host guard"
    exit 75
  fi
  IFS= read -r expected_token < "$guard_file"
  if [[ -z ${AGENT_SKILLS_AGY_GUARD_TOKEN:-} || $AGENT_SKILLS_AGY_GUARD_TOKEN != $expected_token ]]; then
    print -u2 "Antigravity launch blocked: another evaluation owns the host guard"
    exit 75
  fi
fi

exec "$real_binary" "$@"
