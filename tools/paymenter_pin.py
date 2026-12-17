#!/usr/bin/env python3
# MIT, Copyright (c) 2026 Autonomic Engineering.
"""Read paymenter.version, the one file that pins this repository's Paymenter release, and refuse copies of it.

paymenter.version holds one KEY=VALUE line per fact. Shell reads it with `. ./paymenter.version`, GitHub Actions with
`cat paymenter.version >> "$GITHUB_ENV"`, PHP with parse_ini_file(), and Python with read() below:
  PAYMENTER_VERSION         the release tag
  PAYMENTER_COMMIT          the release commit
  PAYMENTER_SOURCE_SHA256   SHA-256 of the commit's uncompressed codeload source tar
  PAYMENTER_LOCK_SHA256     SHA-256 of that source's composer.lock
  PAYMENTER_RELEASE_SHA256  SHA-256 of the official release asset paymenter.tar.gz
To move the pin, edit that file. `python3 tools/paymenter_pin.py` lists tracked files that repeat one of its values.
"""
import fnmatch
from pathlib import Path
import re
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
PIN = ROOT/'paymenter.version'
FORMATS = {'PAYMENTER_VERSION': r'v\d+\.\d+\.\d+', 'PAYMENTER_COMMIT': r'[0-9a-f]{40}',
           'PAYMENTER_SOURCE_SHA256': r'[0-9a-f]{64}', 'PAYMENTER_LOCK_SHA256': r'[0-9a-f]{64}',
           'PAYMENTER_RELEASE_SHA256': r'[0-9a-f]{64}'}
# Records of one audited release. They stay true when the pin moves, and an upgrade re-audits them.
ALLOW = {}


def read(path=PIN):
    """Return the pin as {KEY: value}, refusing a missing, repeated, unknown or malformed line."""
    return parse(Path(path).read_text(), path)


def parse(text, path='paymenter.version'):
    pin = {}
    for number, line in enumerate(text.splitlines(), 1):
        key, equals, value = line.partition('=')
        if not equals or key not in FORMATS or key in pin or not re.fullmatch(FORMATS[key], value):
            raise ValueError(f'{path}:{number}: write each of {", ".join(FORMATS)} once as KEY=VALUE, not {line!r}.')
        pin[key] = value
    if missing := [key for key in FORMATS if key not in pin]:
        raise ValueError(f'{path}: add {", ".join(missing)}.')
    return pin


def copies(root=ROOT, pin_path=PIN, allow=ALLOW):
    """Return 'path:line: message' for each tracked file line that repeats a pinned value."""
    pin = read(pin_path)
    version = re.escape(pin['PAYMENTER_VERSION'][1:])
    pattern = re.compile('|'.join([rf'(?P<PAYMENTER_VERSION>(?<![\w.])v?{version}(?![\w]|\.\d))',
                                   rf'(?P<PAYMENTER_COMMIT>(?<![0-9a-f]){pin["PAYMENTER_COMMIT"][:7]}[0-9a-f]*)',
                                   *(f'(?P<{key}>{pin[key]})' for key in FORMATS if key.endswith('_SHA256'))]))
    names = subprocess.run(['git', '-C', str(root), 'ls-files', '-z'], check=True, capture_output=True).stdout
    pin_name = Path(pin_path).resolve().relative_to(Path(root).resolve()).as_posix()
    found = []
    for name in sorted(filter(None, names.decode().split('\0'))):
        path = Path(root)/name
        if name == pin_name or any(fnmatch.fnmatch(name, glob) for glob in allow) or not path.is_file():
            continue
        try:
            text = path.read_text()
        except UnicodeDecodeError:
            continue
        for number, line in enumerate(text.splitlines(), 1):
            for match in pattern.finditer(line):
                if match.lastgroup == 'PAYMENTER_COMMIT' and not pin['PAYMENTER_COMMIT'].startswith(match.group()):
                    continue
                found.append(f'{name}:{number}: repeats {match.lastgroup} from {pin_name}; read it from that file, '
                             f'or list a record of one release in ALLOW in tools/paymenter_pin.py.')
    return found


if __name__ == '__main__':
    problems = copies()
    print('\n'.join(problems) or 'paymenter.version is the only copy of the Paymenter pin.')
    sys.exit(1 if problems else 0)
