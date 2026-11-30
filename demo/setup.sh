#!/usr/bin/env bash
# Builds the throwaway world demo.tape records: a small Git checkout named
# app/ whose origin is example-org/demo-app, with the launcher and a one-profile
# manifest beside it. Prints the working directory. No network.
set -euo pipefail
repo=$(cd "$(dirname "$0")/.." && pwd)
work=$(mktemp -d)
cp "$repo/merge_evidence.py" "$work/"
cat > "$work/merge-evidence.json" <<'JSON'
{
  "demo-app": {
    "origin": "example-org/demo-app",
    "branch": "main",
    "sources": ["test_calc.py"],
    "steps": [["unit", "{python}", "-m", "unittest", "-q"]]
  }
}
JSON
mkdir "$work/app"
cd "$work/app"
printf 'def add(a, b):\n    return a + b\n' > calc.py
printf 'import unittest\nfrom calc import add\n\n\nclass AddTests(unittest.TestCase):\n    def test_add(self):\n        self.assertEqual(add(2, 3), 5)\n' > test_calc.py
printf '/.tmp/\n__pycache__/\n' > .gitignore
export GIT_CONFIG_GLOBAL=/dev/null GIT_CONFIG_NOSYSTEM=1
git init -q -b main
git -c user.name=demo -c user.email=demo@example.invalid add .
git -c user.name=demo -c user.email=demo@example.invalid commit -qm "demo app"
git remote add origin https://github.com/example-org/demo-app.git
git update-ref refs/remotes/origin/main HEAD
echo "$work"
