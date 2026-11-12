#!/usr/bin/env python3
"""Run the reproducible baseline without requiring Node on the shell PATH."""
from pathlib import Path
import shutil
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
node = shutil.which('node') or next((str(path) for path in (
    Path('/usr/lib/chatgpt/resources/cua_node/bin/node'),
    Path('/usr/local/bin/node'), Path('/usr/bin/node')) if path.is_file()), None)
if not node:
    raise SystemExit('Cần Node.js để chạy kiểm thử giao diện. Cài Node rồi thử lại.')
for command in ([sys.executable, '-m', 'unittest', 'discover', '-s', 'tests', '-v'],
                [node, '--test', 'tests/ui.test.mjs', 'tests/workspace.test.mjs', 'tests/feed.test.mjs', 'tests/tracker.test.mjs'],
                [sys.executable, 'scripts/evaluate.py']):
    print('\n' + ' '.join(command), flush=True)
    subprocess.run(command, cwd=ROOT, check=True)
