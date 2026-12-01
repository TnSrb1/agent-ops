#!/bin/sh
# Builds the demo repository used by the live terminal on the agent-ops site.
#   sh demo/make_demo_repo.sh <target-dir>
# Synthetic: a ten-line calculator and three commits, the last one breaks a test. Author, dates
# and file contents are fixed, so every run gives the same commit ids.
set -eu
target=${1:?usage: make_demo_repo.sh <target-dir>}
[ -e "$target" ] && { echo "refusing to touch existing $target" >&2; exit 1; }
mkdir -p "$target"
cd "$target"

export GIT_AUTHOR_NAME="Demo Worker" GIT_AUTHOR_EMAIL="noreply@demo.invalid"
export GIT_COMMITTER_NAME="Demo Worker" GIT_COMMITTER_EMAIL="noreply@demo.invalid"
export GIT_CONFIG_GLOBAL=/dev/null GIT_CONFIG_SYSTEM=/dev/null

git init -q -b worker/demo .
git config commit.gpgsign false

commit() { # commit <message> <iso date>
    git add -A
    GIT_AUTHOR_DATE="$2" GIT_COMMITTER_DATE="$2" git commit -q -m "$1"
}

printf '__pycache__/\n' > .gitignore
cat > calc.py <<'PY'
def add(a, b):
    return a + b
PY
cat > test_calc.py <<'PY'
import unittest

import calc


class CalcTest(unittest.TestCase):
    def test_add(self):
        self.assertEqual(calc.add(2, 3), 5)


if __name__ == "__main__":
    unittest.main()
PY
commit "add calc.add with a test" "2026-01-05T10:00:00+00:00"

cat >> calc.py <<'PY'


def div(a, b):
    return a / b
PY
python3 - <<'PY'
import re
p = "test_calc.py"
s = open(p).read()
s = s.replace(
    '\n\nif __name__',
    '\n    def test_div(self):\n        self.assertEqual(calc.div(7, 2), 3.5)\n\n\nif __name__',
)
open(p, "w").write(s)
PY
commit "add calc.div with a test" "2026-01-05T11:00:00+00:00"

sed -i 's|return a / b|return a // b|' calc.py
commit "speed up div with integer division" "2026-01-05T12:00:00+00:00"
