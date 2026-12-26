#!/usr/bin/env python3
"""Fetch only the pinned official stock release, verify before extraction."""
import argparse
import hashlib
import pathlib
import tarfile
import urllib.request

from paymenter_pin import read

PIN = read()
URL = f'https://github.com/Paymenter/Paymenter/releases/download/{PIN["PAYMENTER_VERSION"]}/paymenter.tar.gz'
SHA256 = PIN['PAYMENTER_RELEASE_SHA256']
ARCHIVE = f'paymenter-{PIN["PAYMENTER_VERSION"]}.tar.gz'


def download(archive):
    archive = pathlib.Path(archive)
    if not archive.exists():
        archive.parent.mkdir(parents=True, exist_ok=True)
        with urllib.request.urlopen(URL, timeout=120) as response, archive.open('wb') as out:
            while block := response.read(1024 * 1024):
                out.write(block)
    if hashlib.sha256(archive.read_bytes()).hexdigest() != SHA256:
        raise RuntimeError('official release SHA256 mismatch')


def fetch(destination, archive=None):
    destination = pathlib.Path(destination).resolve()
    if destination.exists():
        raise RuntimeError('fixture destination must be new')
    archive = pathlib.Path(archive) if archive else destination.parent / ARCHIVE
    download(archive)
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.mkdir(mode=0o700)
    with tarfile.open(archive) as tar:
        for member in tar.getmembers():
            path = destination / member.name
            if not path.resolve().is_relative_to(destination):
                raise RuntimeError('unsafe stock archive path')
            if member.issym() or member.islnk():
                raise RuntimeError('unexpected stock archive link')
        tar.extractall(destination)
    return destination


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('destination')
    parser.add_argument('--archive')
    args = parser.parse_args()
    fetch(args.destination, args.archive)
