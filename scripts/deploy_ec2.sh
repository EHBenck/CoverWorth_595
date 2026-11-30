#!/usr/bin/env bash
set -euo pipefail

cd "$(git rev-parse --show-toplevel)"

if [[ $# -ne 1 || ! $1 =~ ^[0-9a-fA-F]{7,40}$ ]]; then
    echo "Usage: bash scripts/deploy_ec2.sh <commit-sha>" >&2
    exit 1
fi

if [[ -n $(git status --porcelain) ]]; then
    echo "Working tree has local changes. Review git status before continuing." >&2
    exit 1
fi

current=$(git rev-parse HEAD)
target=$(git rev-parse --verify "$1^{commit}")

if ! git merge-base --is-ancestor "$target" origin/test-env; then
    echo "Target is not in origin/test-env. Fetch origin and verify the commit." >&2
    exit 1
fi

echo "Current commit: $current"
echo "Target commit:  $target"
echo "Files that would change:"
git diff --name-status "$current" "$target"

echo "Dependency or migration changes:"
git diff --name-status "$current" "$target" -- \
    backend/requirements.txt frontend/requirements.txt \
    ':(glob)backend/**/migrations/*.py'