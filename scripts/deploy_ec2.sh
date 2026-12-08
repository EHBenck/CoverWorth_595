#!/usr/bin/env bash
set -euo pipefail

cd "$(git rev-parse --show-toplevel)"

apply=false
if [[ ${1:-} == "--apply" ]]; then
    apply=true
    shift
fi

if [[ $# -ne 1 || ! $1 =~ ^[0-9a-fA-F]{7,40}$ ]]; then
    echo "Usage: bash scripts/deploy_ec2.sh [--apply] COMMIT_SHA" >&2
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
dependency_changes=$(git diff --name-status "$current" "$target" -- \
    backend/requirements.txt frontend/requirements.txt \
    ':(glob)backend/**/migrations/*.py')
printf '%s\n' "${dependency_changes:-None}"

if [[ "$apply" == false ]]; then
    echo "Preview complete. No deployment performed."
    exit 0
fi

if [[ -n "$dependency_changes" ]]; then
    echo "This release needs a separate dependency or migration step." >&2
    exit 1
fi

if ! git merge-base --is-ancestor "$current" "$target"; then
    echo "Apply requires a forward update from the current commit." >&2
    exit 1
fi

if [[ "$current" == "$target" ]]; then
    echo "The target is already checked out. No restart needed."
    exit 0
fi

echo "Rollback commit: $current"
git switch --detach "$target"
.venv/bin/python backend/manage.py check
sudo systemctl restart coverworth-django coverworth-nicegui
curl -fsS --retry 5 --retry-connrefused --retry-delay 2 \
    http://127.0.0.1:8000/api/health/
sudo systemctl is-active coverworth-django coverworth-nicegui
echo "Deployed commit: $target"