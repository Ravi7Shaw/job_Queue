#!/usr/bin/env bash
# Fails if a file that must stay private is tracked by git, or if a key-shaped string
# appears in a tracked file. Runs in CI on every change.
set -euo pipefail
cd "$(git rev-parse --show-toplevel)"

fail=0

private_paths='^(mentor/|.*PACK\.md$|.*\.tfstate(\..*)?$|.*/terraform\.tfvars$|.*/backend\.hcl$|\.env(\..*)?$)'
if git ls-files | grep -E "$private_paths"; then
  echo "ERROR: private files are tracked by git (listed above). Remove them with git rm --cached." >&2
  fail=1
fi

# Client keys start with jqk_, AWS access keys start with AKIA, and private keys start with a PEM header.
if git grep -nE 'jqk_[A-Za-z0-9_-]{20,}|AKIA[0-9A-Z]{16}|-----BEGIN [A-Z ]*PRIVATE KEY-----' -- ':!scripts/check_repo_hygiene.sh' ; then
  echo "ERROR: a secret-looking string is tracked (listed above)." >&2
  fail=1
fi

if [ "$fail" -ne 0 ]; then
  exit 1
fi
echo "Repository hygiene OK: no private or secret files are tracked."
