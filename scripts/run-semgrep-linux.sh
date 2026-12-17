#!/bin/sh

set -eu

# The Python CLI brings its own incompatible dependency pins. Only the native
# scanner and its sibling libraries are needed on GitHub's Linux x64 runners.
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
version=1.173.0
sha256=cb21aa06246bdd79d3e9e7f9118ec7baecb1be39cf89c46e07af13b4128d7b79
wheel="semgrep-$version-cp310.cp311.cp312.cp313.cp314.py310.py311.py312.py313.py314-none-manylinux_2_34_x86_64.whl"
url="https://files.pythonhosted.org/packages/32/ea/dbcdc05e4954be743f8f87a8feb41eabd3a2d13bd34687bfaae864a2c315/$wheel"

curl --fail --silent --show-error --proto '=https' --tlsv1.2 \
  --retry 2 --max-time 300 --max-filesize 73400320 \
  --output "$work/scanner.whl" "$url"
printf '%s  %s\n' "$sha256" "$work/scanner.whl" | sha256sum --check -

bin="semgrep-$version.data/purelib/semgrep/bin"
unzip -q "$work/scanner.whl" "$bin/semgrep-core" "$bin/libs/*" -d "$work"
# The executable selects the CLI by argv[0]. This release needs --experimental
# to keep scan and --validate on the native path without invoking pysemgrep.
scanner="$work/$bin/osemgrep"
mv "$work/$bin/semgrep-core" "$scanner"
chmod 0755 "$scanner"

scan() {
  "$scanner" scan --experimental --metrics=off "$@"
}

expected=$(jq -er .semgrepVersion .semgrep/packs.lock.json)
actual=$(scan --version)
if [ "$actual" != "$expected" ]; then
  echo "Semgrep version differs from the rule-pack lock" >&2
  exit 1
fi

# Confirm that a finding fails the job. A scanner error must also fail closed.
printf '%s\n' 'print("scanner_probe")' >"$work/probe.py"
status=0
scan --json --error --lang python --pattern 'print("scanner_probe")' "$work/probe.py" >"$work/probe.json" 2>"$work/probe.log" || status=$?
if [ "$status" -ne 1 ] || ! jq -e '(.results | length) == 1 and .errors == []' "$work/probe.json" >/dev/null; then
  cat "$work/probe.log" >&2
  echo "Expected Semgrep to report one test finding and exit 1" >&2
  exit 1
fi

scan "$@"
