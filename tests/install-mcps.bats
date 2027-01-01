#!/usr/bin/env bats

bats_require_minimum_version 1.5.0

load 'test_helper/mcp-installer.bash'

setup() {
  setup_installer_test
}

@test "prints help without running preflight" {
  run "$INSTALLER" --help

  [ "$status" -eq 0 ]
  [[ "$output" == *'Usage: ./scripts/install-mcps.sh'* ]]
}

@test "rejects an unknown harness" {
  run "$INSTALLER" --harness unknown

  [ "$status" -eq 1 ]
  [[ "$output" == *'unknown harness: unknown'* ]]
}

@test "rejects an unsafe installation home" {
  run env MCP_INSTALL_HOME=relative "$INSTALLER" --dry-run --harness cursor

  [ "$status" -eq 1 ]
  [[ "$output" == *'installation home must be an absolute path other than /'* ]]
}

@test "rejects an unsafe local command in a fragment" {
  fragment="$TEST_ROOT/unsafe-fragment.json"
  cat >"$fragment" <<'EOF'
{
  "plugins": {"install": [], "remove": []},
  "mcpServers": {
    "unsafe": {"type": "stdio", "localCommand": "../unsafe", "args": []}
  }
}
EOF

  run env MCP_CODEX_FRAGMENT="$fragment" \
    "$INSTALLER" --dry-run --harness cursor

  [ "$status" -eq 1 ]
  [[ "$output" == *'invalid harness MCP fragment'* ]]
}

@test "rejects overridesPlugin outside a Codex stdio entry" {
  fragment="$TEST_ROOT/invalid-claude-override.json"
  jq '.mcpServers["browser-tools"].overridesPlugin = true' \
    "$REPO_ROOT/mcp/claude/mcp-fragment.json" >"$fragment"

  run env MCP_CLAUDE_FRAGMENT="$fragment" \
    "$INSTALLER" --dry-run --harness cursor

  [ "$status" -eq 1 ]
  [[ "$output" == *'invalid harness MCP fragment'* ]]
}

@test "rejects a non-positive Codex startup timeout" {
  fragment="$TEST_ROOT/invalid-codex-timeout.json"
  jq '.mcpServers["chrome-devtools"].startupTimeoutSec = 0' \
    "$REPO_ROOT/mcp/codex/mcp-fragment.json" >"$fragment"

  run env MCP_CODEX_FRAGMENT="$fragment" \
    "$INSTALLER" --dry-run --harness cursor

  [ "$status" -eq 1 ]
  [[ "$output" == *'invalid harness MCP fragment'* ]]
}

@test "rejects a fragment that no longer matches the baseline" {
  fragment="$TEST_ROOT/incomplete-fragment.json"
  jq 'del(.mcpServers.github)' \
    "$REPO_ROOT/mcp/codex/mcp-fragment.json" >"$fragment"

  run env MCP_CODEX_FRAGMENT="$fragment" \
    "$INSTALLER" --dry-run --harness cursor

  [ "$status" -eq 1 ]
  [[ "$output" == *'Codex fragment does not match the baseline manifest'* ]]
}

@test "rejects an unpinned package in a fragment" {
  fragment="$TEST_ROOT/unpinned-fragment.json"
  jq '(.mcpServers["browser-tools"].args[1]) = "@agentdeskai/browser-tools-mcp@latest"' \
    "$REPO_ROOT/mcp/codex/mcp-fragment.json" >"$fragment"

  run env MCP_CODEX_FRAGMENT="$fragment" \
    "$INSTALLER" --dry-run --harness cursor

  [ "$status" -eq 1 ]
  [[ "$output" == *'harness fragment is missing package pin'* ]]
}

@test "fails when the Node runtime check fails" {
  export MCP_TEST_NODE_FAILURE=1

  run "$INSTALLER" --dry-run --harness cursor

  [ "$status" -eq 1 ]
  [[ "$output" == *'the NVM default Node runtime is unavailable'* ]]
}

@test "accepts the minimum Discord MCP Node runtime" {
  export MCP_TEST_NODE_VERSION=v22.12.0

  run "$INSTALLER" --dry-run --harness cursor

  [ "$status" -eq 0 ]
}

@test "rejects a Node runtime below the Discord MCP minimum" {
  export MCP_TEST_NODE_VERSION=v22.11.0

  run "$INSTALLER" --dry-run --harness cursor

  [ "$status" -eq 1 ]
  [[ "$output" == *'@discord-mcp/cli@0.23.0 requires Node 22.12 or newer'* ]]
  [[ "$output" == *'the NVM default reports v22.11.0'* ]]
  [[ "$output" == *'Set a supported NVM default and rerun.'* ]]
}

@test "requires a readable Hugging Face credential only for clients using the local bridge" {
  export MCP_TEST_OP_FAILURE=hf

  run "$INSTALLER" --dry-run --harness cursor

  [ "$status" -eq 1 ]
  [[ "$output" == *'1Password reference op://Private/hugging face/user access token is unavailable'* ]]

  run "$INSTALLER" --dry-run --harness claude

  [ "$status" -eq 0 ]
}

@test "fails when the Discord Keychain item is unavailable" {
  export MCP_TEST_SECURITY_FAILURE=discord

  run "$INSTALLER" --dry-run --harness cursor

  [ "$status" -eq 1 ]
  [[ "$output" == *'Keychain item DISCORD_MCP_TOKEN is missing'* ]]
}

@test "fails when the GitHub 1Password reference is unavailable" {
  export MCP_TEST_OP_FAILURE=1

  run "$INSTALLER" --dry-run --harness cursor

  [ "$status" -eq 1 ]
  [[ "$output" == *'1Password reference op://Private/GITHUB_MCP_PAT/credential is unavailable'* ]]
}

@test "preflight checks the machine-local GitHub 1Password reference" {
  mkdir -p "$INSTALL_HOME/.config/github-mcp-1password"
  printf '%s\n' op://Work/GitHub/token \
    >"$INSTALL_HOME/.config/github-mcp-1password/op-reference"
  export MCP_TEST_OP_FAILURE=1

  run "$INSTALLER" --dry-run --harness cursor

  [ "$status" -eq 1 ]
  [[ "$output" == *'1Password reference op://Work/GitHub/token is unavailable'* ]]
}

@test "fails when the 1Password CLI is unavailable" {
  run env MCP_OP_BIN="$TEST_ROOT/missing-op" \
    "$INSTALLER" --dry-run --harness cursor

  [ "$status" -eq 1 ]
  [[ "$output" == *"1Password CLI is unavailable at $TEST_ROOT/missing-op"* ]]
}

@test "dry run renders Codex and Claude reconciliation without mutation" {
  run "$INSTALLER" --dry-run --harness codex --harness claude

  [ "$status" -eq 0 ]
  [[ "$output" == *'codex plugin remove github@claude-plugins-official'* ]]
  [[ "$output" == *'claude plugin uninstall --scope user --yes github@claude-plugins-official'* ]]
  [[ "$output" == *"codex mcp add github -- $INSTALL_HOME/.local/bin/github-mcp-1password stdio"* ]]
  [[ "$output" == *"codex mcp add chrome-devtools -- $INSTALL_HOME/.local/bin/chrome-devtools-vivaldi"* ]]
  [[ "$output" == *"update-codex-mcp-config.cjs $INSTALL_HOME/.codex/config.toml chrome-devtools 20"* ]]
  [[ "$output" == *"claude mcp add --scope user github -- $INSTALL_HOME/.local/bin/github-mcp-1password stdio"* ]]
  [[ "$output" == *"codex mcp add discord -- $INSTALL_HOME/.local/bin/discord-mcp-keychain"* ]]
  [[ "$output" == *"claude mcp add --scope user discord -- $INSTALL_HOME/.local/bin/discord-mcp-keychain"* ]]
  [ ! -e "$INSTALL_HOME/.local/bin/github-mcp-1password" ]
  [ ! -e "$INSTALL_HOME/.agents/mcp-backups" ]
}

@test "installs Cursor links and backs up an existing config" {
  mkdir -p "$INSTALL_HOME/.cursor"
  printf 'existing-config\n' >"$INSTALL_HOME/.cursor/mcp.json"

  run "$INSTALLER" --harness cursor

  [ "$status" -eq 0 ]
  [ -L "$INSTALL_HOME/.cursor/mcp.json" ]
  [ "$(readlink "$INSTALL_HOME/.cursor/mcp.json")" = \
    "$REPO_ROOT/mcp/cursor/mcp.json" ]
  backup_files=("$INSTALL_HOME"/.agents/mcp-backups/*/cursor-mcp.json)
  [ "${#backup_files[@]}" -eq 1 ]
  [ "$(<"${backup_files[0]}")" = existing-config ]
}

@test "removes the retired GitHub Keychain wrapper link" {
  mkdir -p "$INSTALL_HOME/.local/bin"
  ln -s "$REPO_ROOT/mcp/bin/github-mcp-keychain" \
    "$INSTALL_HOME/.local/bin/github-mcp-keychain"

  run "$INSTALLER" --harness cursor

  [ "$status" -eq 0 ]
  [[ "$output" == *"Removed retired wrapper $INSTALL_HOME/.local/bin/github-mcp-keychain"* ]]
  [ ! -L "$INSTALL_HOME/.local/bin/github-mcp-keychain" ]
  [ "$(readlink "$INSTALL_HOME/.local/bin/github-mcp-1password")" = \
    "$REPO_ROOT/mcp/bin/github-mcp-1password" ]
}

@test "a second installation is idempotent" {
  run "$INSTALLER" --harness cursor
  [ "$status" -eq 0 ]

  run "$INSTALLER" --harness cursor

  [ "$status" -eq 0 ]
  [[ "$output" == *'MCP installation complete; no changes were necessary.'* ]]
}

@test "installs a missing Codex marketplace" {
  export MCP_TEST_CODEX_MARKETPLACE=missing

  run "$INSTALLER" --dry-run --harness codex

  [ "$status" -eq 0 ]
  [[ "$output" == *'codex plugin marketplace add anthropics/claude-plugins-official --json'* ]]
}

@test "fails when a required Codex plugin is disabled" {
  export MCP_TEST_CODEX_PLUGIN_MODE=disabled-aikido

  run "$INSTALLER" --dry-run --harness codex

  [ "$status" -eq 1 ]
  [[ "$output" == *'Codex plugin is installed but disabled: aikido@claude-plugins-official'* ]]
}

@test "installs a missing Claude plugin" {
  export MCP_TEST_CLAUDE_PLUGIN_MODE=missing-semgrep

  run "$INSTALLER" --dry-run --harness claude

  [ "$status" -eq 0 ]
  [[ "$output" == *'claude plugin install --scope user --yes semgrep@claude-plugins-official'* ]]
}

@test "keeps a matching Codex stdio MCP" {
  jq -n \
    --arg command "$INSTALL_HOME/.local/bin/npx" \
    '{transport:{type:"stdio",command:$command,args:["-y","@agentdeskai/browser-tools-mcp@1.2.0"]}}' \
    >"$MCP_TEST_STATE/codex-mcp-browser-tools.json"

  run "$INSTALLER" --dry-run --harness codex

  [ "$status" -eq 0 ]
  [[ "$output" == *'Codex MCP ready: browser-tools'* ]]
  [[ "$output" != *'codex mcp add browser-tools'* ]]
}

@test "replaces a mismatched Codex stdio MCP" {
  printf '%s\n' \
    '{"transport":{"type":"stdio","command":"/unexpected","args":[]}}' \
    >"$MCP_TEST_STATE/codex-mcp-browser-tools.json"

  run "$INSTALLER" --dry-run --harness codex

  [ "$status" -eq 0 ]
  [[ "$output" == *'codex mcp remove browser-tools'* ]]
  [[ "$output" == *'codex mcp add browser-tools'* ]]
}

@test "overlays the Chrome DevTools plugin without removing its server" {
  printf '%s\n' \
    '{"transport":{"type":"stdio","command":"npx","args":["chrome-devtools-mcp@1.7.0"]}}' \
    >"$MCP_TEST_STATE/codex-mcp-chrome-devtools.json"

  run "$INSTALLER" --dry-run --harness codex

  [ "$status" -eq 0 ]
  [[ "$output" == *'Codex plugin ready: chrome-devtools-mcp@claude-plugins-official'* ]]
  [[ "$output" != *'codex mcp remove chrome-devtools'* ]]
  [[ "$output" == *"codex mcp add chrome-devtools -- $INSTALL_HOME/.local/bin/chrome-devtools-vivaldi"* ]]
}

@test "keeps a matching Vivaldi override with its startup timeout" {
  jq -n \
    --arg command "$INSTALL_HOME/.local/bin/chrome-devtools-vivaldi" \
    '{transport:{type:"stdio",command:$command,args:[]},startup_timeout_sec:20}' \
    >"$MCP_TEST_STATE/codex-mcp-chrome-devtools.json"

  run "$INSTALLER" --dry-run --harness codex

  [ "$status" -eq 0 ]
  [[ "$output" == *'Codex MCP ready: chrome-devtools'* ]]
  [[ "$output" != *'codex mcp add chrome-devtools'* ]]
}

@test "fails verification when a plugin server masks a missing override" {
  mkdir -p "$INSTALL_HOME/.codex"
  cat >"$INSTALL_HOME/.codex/config.toml" <<'EOF'
[mcp_servers.chrome-devtools]
command = "npx"
args = ["chrome-devtools-mcp@1.7.0"]
EOF
  printf '%s\n' \
    '{"transport":{"type":"stdio","command":"npx","args":["chrome-devtools-mcp@1.7.0"]}}' \
    >"$MCP_TEST_STATE/codex-mcp-chrome-devtools.json"
  export MCP_TEST_CODEX_ADD_NOOP=chrome-devtools

  run "$INSTALLER" --harness codex

  [ "$status" -eq 1 ]
  [[ "$output" == *'Codex MCP verification failed: chrome-devtools'* ]]
}

@test "Vivaldi wrapper launches the pinned MCP with a persistent profile" {
  wrapper_dir="$TEST_ROOT/vivaldi-wrapper"
  mkdir -p "$wrapper_dir"
  cp "$VIVALDI_WRAPPER" "$wrapper_dir/chrome-devtools-vivaldi"
  cat >"$wrapper_dir/npx" <<'EOF'
#!/bin/sh
printf '%s\n' "$*"
EOF
  chmod +x "$wrapper_dir/chrome-devtools-vivaldi" "$wrapper_dir/npx"
  write_success_command vivaldi

  run env HOME="$INSTALL_HOME" \
    CHROME_DEVTOOLS_VIVALDI_BIN="$FAKE_BIN/vivaldi" \
    "$wrapper_dir/chrome-devtools-vivaldi"

  [ "$status" -eq 0 ]
  [ "$output" = "-y chrome-devtools-mcp@1.7.0 --categoryExtensions --executablePath $FAKE_BIN/vivaldi --userDataDir $INSTALL_HOME/.cache/chrome-devtools-mcp/vivaldi-profile" ]
  [ -d "$INSTALL_HOME/.cache/chrome-devtools-mcp/vivaldi-profile" ]
}

@test "Vivaldi wrapper fails closed when the browser is unavailable" {
  wrapper_dir="$TEST_ROOT/vivaldi-wrapper"
  mkdir -p "$wrapper_dir"
  cp "$VIVALDI_WRAPPER" "$wrapper_dir/chrome-devtools-vivaldi"
  write_success_command npx
  cp "$FAKE_BIN/npx" "$wrapper_dir/npx"
  chmod +x "$wrapper_dir/chrome-devtools-vivaldi" "$wrapper_dir/npx"

  run env HOME="$INSTALL_HOME" \
    CHROME_DEVTOOLS_VIVALDI_BIN="$FAKE_BIN/missing-vivaldi" \
    "$wrapper_dir/chrome-devtools-vivaldi"

  [ "$status" -eq 69 ]
  [[ "$output" == *'Vivaldi is unavailable'* ]]
}

@test "Vivaldi wrapper fails closed when HOME is unavailable" {
  run env -u HOME "$VIVALDI_WRAPPER"

  [ "$status" -eq 64 ]
  [[ "$output" == *'HOME is unavailable'* ]]
}

@test "Vivaldi wrapper fails closed when the npx launcher is unavailable" {
  wrapper_dir="$TEST_ROOT/vivaldi-wrapper"
  mkdir -p "$wrapper_dir"
  cp "$VIVALDI_WRAPPER" "$wrapper_dir/chrome-devtools-vivaldi"
  chmod +x "$wrapper_dir/chrome-devtools-vivaldi"
  write_success_command vivaldi

  run env HOME="$INSTALL_HOME" \
    CHROME_DEVTOOLS_VIVALDI_BIN="$FAKE_BIN/vivaldi" \
    "$wrapper_dir/chrome-devtools-vivaldi"

  [ "$status" -eq 69 ]
  [[ "$output" == *'tracked npx launcher is unavailable'* ]]
}

@test "Vivaldi wrapper rejects a relative profile path" {
  wrapper_dir="$TEST_ROOT/vivaldi-wrapper"
  mkdir -p "$wrapper_dir"
  cp "$VIVALDI_WRAPPER" "$wrapper_dir/chrome-devtools-vivaldi"
  write_success_command npx
  cp "$FAKE_BIN/npx" "$wrapper_dir/npx"
  chmod +x "$wrapper_dir/chrome-devtools-vivaldi" "$wrapper_dir/npx"
  write_success_command vivaldi

  run env HOME="$INSTALL_HOME" \
    CHROME_DEVTOOLS_VIVALDI_BIN="$FAKE_BIN/vivaldi" \
    CHROME_DEVTOOLS_VIVALDI_PROFILE_DIR=relative/profile \
    "$wrapper_dir/chrome-devtools-vivaldi"

  [ "$status" -eq 64 ]
  [[ "$output" == *'profile path must be absolute'* ]]
}

@test "Vivaldi wrapper refuses the root directory as a profile" {
  wrapper_dir="$TEST_ROOT/vivaldi-wrapper"
  mkdir -p "$wrapper_dir"
  cp "$VIVALDI_WRAPPER" "$wrapper_dir/chrome-devtools-vivaldi"
  write_success_command npx
  cp "$FAKE_BIN/npx" "$wrapper_dir/npx"
  chmod +x "$wrapper_dir/chrome-devtools-vivaldi" "$wrapper_dir/npx"
  write_success_command vivaldi

  run env HOME="$INSTALL_HOME" \
    CHROME_DEVTOOLS_VIVALDI_BIN="$FAKE_BIN/vivaldi" \
    CHROME_DEVTOOLS_VIVALDI_PROFILE_DIR=/ \
    "$wrapper_dir/chrome-devtools-vivaldi"

  [ "$status" -eq 64 ]
  [[ "$output" == *'refusing to use / as the profile path'* ]]
}

@test "keeps a matching Claude stdio MCP" {
  jq -n \
    --arg command "$INSTALL_HOME/.local/bin/github-mcp-1password" \
    '{mcpServers:{github:{type:"stdio",command:$command,args:["stdio"]}}}' \
    >"$INSTALL_HOME/.claude.json"

  run "$INSTALLER" --dry-run --harness claude

  [ "$status" -eq 0 ]
  [[ "$output" == *'Claude MCP ready: github'* ]]
  [[ "$output" != *'claude mcp add --scope user github'* ]]
}

@test "GitHub wrapper exposes the 1Password value only to its child" {
  run env \
    HOME="$INSTALL_HOME" \
    GITHUB_MCP_OP_BIN="$FAKE_BIN/op" \
    MCP_BIN="$FAKE_BIN/github-mcp-server" \
    "$WRAPPER"

  [ "$status" -eq 0 ]
  [ "$output" = stdio ]
  [[ "$output" != *'test-credential'* ]]
}

@test "GitHub wrapper reads an overridden 1Password reference" {
  run env \
    GITHUB_MCP_OP_BIN="$FAKE_BIN/op" \
    GITHUB_MCP_OP_REFERENCE=op://Work/GitHub/token \
    MCP_TEST_OP_EXPECTED_REFERENCE=op://Work/GitHub/token \
    MCP_BIN="$FAKE_BIN/github-mcp-server" \
    "$WRAPPER"

  [ "$status" -eq 0 ]
  [ "$output" = stdio ]
}

@test "GitHub wrapper reads the machine-local 1Password reference" {
  mkdir -p "$INSTALL_HOME/.config/github-mcp-1password"
  printf '%s\n' op://Work/GitHub/token \
    >"$INSTALL_HOME/.config/github-mcp-1password/op-reference"

  run env \
    HOME="$INSTALL_HOME" \
    GITHUB_MCP_OP_BIN="$FAKE_BIN/op" \
    MCP_TEST_OP_EXPECTED_REFERENCE=op://Work/GitHub/token \
    MCP_BIN="$FAKE_BIN/github-mcp-server" \
    "$WRAPPER"

  [ "$status" -eq 0 ]
  [ "$output" = stdio ]
}

@test "GitHub wrapper fails closed when 1Password cannot read the reference" {
  run env \
    HOME="$INSTALL_HOME" \
    GITHUB_MCP_OP_BIN="$FAKE_BIN/op" \
    MCP_TEST_OP_FAILURE=1 \
    MCP_BIN="$FAKE_BIN/github-mcp-server" \
    "$WRAPPER"

  [ "$status" -eq 1 ]
  [[ "$output" == *'cannot read op://Private/GITHUB_MCP_PAT/credential from 1Password'* ]]
}

@test "GitHub wrapper fails closed when the 1Password CLI is unavailable" {
  run -127 env \
    GITHUB_MCP_OP_BIN="$TEST_ROOT/missing-op" \
    MCP_BIN="$FAKE_BIN/github-mcp-server" \
    "$WRAPPER"

  [[ "$output" == *'GITHUB_MCP_OP_BIN must be an absolute executable path'* ]]
}

@test "GitHub wrapper rejects a relative 1Password CLI override" {
  run -127 env \
    GITHUB_MCP_OP_BIN=op \
    MCP_BIN="$FAKE_BIN/github-mcp-server" \
    "$WRAPPER"

  [[ "$output" == *'GITHUB_MCP_OP_BIN must be an absolute executable path'* ]]
}

@test "Hugging Face bridge uses the same machine-local reference as preflight and refuses an empty token" {
  mkdir -p "$INSTALL_HOME/.config/hf-mcp-remote"
  export MCP_TEST_HF_REFERENCE='op://Work/Hub/user access token'
  printf '%s\n' "$MCP_TEST_HF_REFERENCE" >"$INSTALL_HOME/.config/hf-mcp-remote/op-reference"

  run "$INSTALLER" --harness cursor
  [ "$status" -eq 0 ]

  cat >"$FAKE_BIN/hf-node" <<'EOF'
#!/bin/sh
[ "$HF_MCP_TOKEN" = test-hf-credential ] || exit 1
printf 'authenticated bridge\n'
EOF
  chmod +x "$FAKE_BIN/hf-node"
  ln -sf "$FAKE_BIN/hf-node" "$INSTALL_HOME/.local/bin/nvm-default-exec"
  export HF_MCP_LOG_STDERR=0

  run env HOME="$INSTALL_HOME" "$INSTALL_HOME/.local/bin/hf-mcp-remote"
  [ "$status" -eq 0 ]
  [ "$output" = 'authenticated bridge' ]

  run env HOME="$INSTALL_HOME" HF_MCP_TOKEN=stale MCP_TEST_OP_FAILURE=empty-hf \
    "$INSTALL_HOME/.local/bin/hf-mcp-remote"
  [ "$status" -eq 1 ]
  [[ "$output" == *'cannot read op://Work/Hub/user access token from 1Password'* ]]
}

@test "Discord wrapper exposes the Keychain value only to its pinned child" {
  run "$DISCORD_WRAPPER"

  [ "$status" -eq 0 ]
  [ "$output" = '-y @discord-mcp/cli@0.23.0 serve --profile agent-coordination' ]
  [[ "$output" != *'test-credential'* ]]
}

@test "Discord wrapper fails closed when the Keychain item is missing" {
  export MCP_TEST_SECURITY_FAILURE=discord

  run "$DISCORD_WRAPPER"

  [ "$status" -eq 1 ]
  [[ "$output" == *'Keychain item DISCORD_MCP_TOKEN is missing'* ]]
}

@test "Discord wrapper fails closed with a profile setup instruction" {
  export MCP_TEST_DISCORD_PROFILE_MISSING=1

  run "$DISCORD_WRAPPER"

  [ "$status" -eq 1 ]
  [[ "$output" == *'profile agent-coordination is missing'* ]]
  [[ "$output" == *'--setup-discord'* ]]
  [[ "$output" != *'test-credential'* ]]
}

@test "Discord setup creates a non-secret pinned profile" {
  export MCP_TEST_DISCORD_PROFILE_MISSING=1

  run "$DISCORD_WRAPPER" setup

  [ "$status" -eq 0 ]
  [[ "$output" == *'-y @discord-mcp/cli@0.23.0 setup --profile agent-coordination --client generic --tool-surface progressive'* ]]
  [[ "$output" != *'test-credential'* ]]
  [ -e "$MCP_TEST_STATE/discord-profile-ready" ]
}

@test "installer runs the guided Discord profile setup after linking wrappers" {
  export MCP_TEST_DISCORD_PROFILE_MISSING=1

  run "$INSTALLER" --setup-discord --harness cursor

  [ "$status" -eq 0 ]
  [[ "$output" == *'Ensuring the non-secret Discord MCP profile is configured'* ]]
  [[ "$output" == *'-y @discord-mcp/cli@0.23.0 setup --profile agent-coordination --client generic --tool-surface progressive'* ]]
  [ -e "$MCP_TEST_STATE/discord-profile-ready" ]
}

@test "Discord extends every baseline" {
  jq -e '.npmPackages.discord == "@discord-mcp/cli@0.23.0"' \
    "$REPO_ROOT/mcp/manifest.json" >/dev/null
  jq -e '.credentials.discord == {source:"macos-keychain",service:"DISCORD_MCP_TOKEN",account:"current-user",environmentVariable:"DISCORD_TOKEN"}' \
    "$REPO_ROOT/mcp/manifest.json" >/dev/null
  jq -e '.mcpServers.discord == {type:"stdio",localCommand:"discord-mcp-keychain",args:[]}' \
    "$REPO_ROOT/mcp/codex/mcp-fragment.json" >/dev/null
  jq -e '.mcpServers.discord == {type:"stdio",localCommand:"discord-mcp-keychain",args:[]}' \
    "$REPO_ROOT/mcp/claude/mcp-fragment.json" >/dev/null
  jq -e '.mcpServers.discord == {command:"/bin/sh",args:["-c","exec \"$HOME/.local/bin/discord-mcp-keychain\""]}' \
    "$REPO_ROOT/mcp/cursor/mcp.json" >/dev/null
  jq -e '.mcpServers.discord == {command:"/bin/sh",args:["-c","exec \"$HOME/.local/bin/discord-mcp-keychain\""]}' \
    "$REPO_ROOT/mcp/antigravity/mcp_config.json" >/dev/null
}

@test "installs a missing Claude marketplace" {
  export MCP_TEST_CLAUDE_MARKETPLACE=missing

  run "$INSTALLER" --dry-run --harness claude

  [ "$status" -eq 0 ]
  [[ "$output" == *'claude plugin marketplace add anthropics/claude-plugins-official --scope user'* ]]
}

@test "enables a disabled Claude plugin" {
  export MCP_TEST_CLAUDE_PLUGIN_MODE=disabled-context7

  run "$INSTALLER" --dry-run --harness claude

  [ "$status" -eq 0 ]
  [[ "$output" == *'claude plugin enable --scope user context7@claude-plugins-official'* ]]
}

@test "keeps a matching Claude HTTP MCP" {
  jq -n \
    '{mcpServers:{hf:{type:"http",url:"https://huggingface.co/mcp"}}}' \
    >"$INSTALL_HOME/.claude.json"

  run "$INSTALLER" --dry-run --harness claude

  [ "$status" -eq 0 ]
  [[ "$output" == *'Claude MCP ready: hf'* ]]
  [[ "$output" != *'claude mcp add --scope user --transport http hf'* ]]
}

@test "replaces a mismatched Claude HTTP MCP" {
  jq -n \
    '{mcpServers:{hf:{type:"http",url:"https://example.invalid/mcp"}}}' \
    >"$INSTALL_HOME/.claude.json"

  run "$INSTALLER" --dry-run --harness claude

  [ "$status" -eq 0 ]
  [[ "$output" == *'claude mcp remove --scope user hf'* ]]
  [[ "$output" == *'claude mcp add --scope user --transport http hf https://huggingface.co/mcp'* ]]
}

@test "installs the Antigravity configuration link" {
  run "$INSTALLER" --harness antigravity

  [ "$status" -eq 0 ]
  [ -L "$INSTALL_HOME/.gemini/config/mcp_config.json" ]
  [ "$(readlink "$INSTALL_HOME/.gemini/config/mcp_config.json")" = \
    "$REPO_ROOT/mcp/antigravity/mcp_config.json" ]
}

@test "refuses to overwrite an existing backup" {
  cat >"$FAKE_BIN/date" <<'EOF'
#!/bin/sh
printf '20000101-000000\n'
EOF
  chmod +x "$FAKE_BIN/date"
  mkdir -p \
    "$INSTALL_HOME/.local/bin" \
    "$INSTALL_HOME/.agents/mcp-backups/20000101-000000"
  printf 'existing-wrapper\n' >"$INSTALL_HOME/.local/bin/aikido-mcp-isolated-home.cjs"
  printf 'existing-backup\n' > \
    "$INSTALL_HOME/.agents/mcp-backups/20000101-000000/local-bin-aikido-mcp-isolated-home.cjs"

  run "$INSTALLER" --harness cursor

  [ "$status" -eq 1 ]
  [[ "$output" == *'backup collision at'* ]]
  [ ! -L "$INSTALL_HOME/.local/bin/aikido-mcp-isolated-home.cjs" ]
}
