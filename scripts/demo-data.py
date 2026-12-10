"""Build a disposable demo instance with fictional courses, mail and study blocks.

Thin wrapper around ``academic_os.demo`` for source checkouts; the portable package has
the same thing as ``AcademicOS.exe --cli demo --output demo``. See docs/DEMO.md.

    python scripts/demo-data.py --output demo
    python -m academic_os.cli --config demo/config.json run
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))
from academic_os.demo import create  # noqa: E402


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument('--output', type=Path, required=True, help='New directory for config.json and data/')
    parser.add_argument('--port', type=int, default=8775, help='Workbench port; the read-only board uses port+1')
    parser.add_argument('--password', help='Demo login password (default: random, printed once)')
    args = parser.parse_args()
    result = create(args.output, args.port, args.password)
    print(f'Demo instance: {result["config"]}')
    print(f'Study blocks scheduled: {result["study_blocks"]}; unplaced items: {result["unplaced"]}')
    print(f'Login: demo / {result["login"]["password"]}   ->  {result["login"]["url"]}')


if __name__ == '__main__':
    main()
