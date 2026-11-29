#!/usr/bin/env python3
"""Render an AUR recipe for the newest stable, unmodified upstream Karere."""
from __future__ import annotations

import hashlib
import os
import re
import subprocess
import sys
import tarfile
import urllib.parse
import urllib.request
from pathlib import Path

UPSTREAM = "https://github.com/tobagin/karere"
TAG = re.compile(r"v[0-9]+\.[0-9]+\.[0-9]+")
TEMPLATE = Path(__file__).with_name("PKGBUILD.in")


def stable_tag() -> str:
    refs = subprocess.check_output(
        ["git", "ls-remote", "--tags", "--refs", UPSTREAM + ".git", "refs/tags/v*"],
        text=True,
    )
    tags = [
        line.split()[-1].removeprefix("refs/tags/")
        for line in refs.splitlines()
        if line.strip()
    ]
    stable = [tag for tag in tags if TAG.fullmatch(tag)]
    if not stable:
        raise ValueError("no stable upstream release found")
    return max(stable, key=lambda tag: tuple(map(int, tag[1:].split("."))))


def cef_metadata(manifest: str, download_script: str) -> tuple[str, str, str]:
    """Read the x86_64 CEF pin and cross-check the upstream download script."""
    module = re.search(
        r"(?ms)^  - name: cef-binaries[ \t]*\n(.*?)(?=^  - name:|\Z)",
        manifest,
    )
    if module is None:
        raise ValueError("missing CEF module")
    matches = []
    for archive in re.findall(
        r"(?ms)^      - type: archive[ \t]*\n(.*?)(?=^      - type:|\Z)",
        module.group(1),
    ):
        if not re.search(r"(?m)^\s*only-arches:\s*\[x86_64\]\s*$", archive):
            continue
        url = re.search(r"(?m)^\s*url:\s*(\S+)\s*$", archive)
        sha = re.search(r"(?m)^\s*sha256:\s*([a-fA-F0-9]{64})\s*$", archive)
        if not url or not sha:
            raise ValueError("missing CEF URL or SHA256")
        matches.append((url.group(1), sha.group(1).lower()))
    if len(matches) != 1:
        raise ValueError("expected exactly one x86_64 CEF archive")
    url, sha = matches[0]
    version = re.search(
        r'^CEF_VERSION="\$\{CEF_VERSION:-([^}]+)\}"$',
        download_script,
        re.MULTILINE,
    )
    if not version:
        raise ValueError("missing upstream CEF_VERSION")
    directory = f"cef_binary_{version.group(1)}_linux64_minimal"
    if not re.fullmatch(r"cef_binary_[A-Za-z0-9.+_-]+_linux64_minimal", directory):
        raise ValueError("unexpected CEF directory name")
    decoded = urllib.parse.unquote(url)
    if not re.fullmatch(
        r"https://github\.com/tobagin/karere/releases/download/"
        r"cef-[0-9]+\.[0-9]+\.[0-9]+-proprietary-codecs(?:-[0-9]+)?/"
        r"cef_binary_[A-Za-z0-9.+_-]+_linux64_minimal\.zip",
        decoded,
    ):
        raise ValueError(f"unexpected CEF URL: {decoded}")
    if decoded.rsplit("/", 1)[-1] != directory + ".zip":
        raise ValueError("CEF versions in manifest and download script disagree")
    # Restrict the original, encoded URL as well: it is interpolated into shell.
    if not re.fullmatch(r"https://[A-Za-z0-9./%+_-]+", url):
        raise ValueError("unsafe CEF URL")
    return directory, url, sha


def download_source(url: str, dest: Path) -> str:
    digest = hashlib.sha256()
    req = urllib.request.Request(url, headers={"User-Agent": "karere-aur-ci"})
    try:
        with urllib.request.urlopen(req, timeout=120) as response, dest.open("wb") as out:
            while chunk := response.read(1024 * 1024):
                digest.update(chunk)
                out.write(chunk)
    except BaseException:
        dest.unlink(missing_ok=True)
        raise
    return digest.hexdigest()


def render(template: str, values: dict[str, str]) -> str:
    for key, value in values.items():
        token = f"@{key}@"
        if token not in template:
            raise ValueError(f"missing template token {token}")
        template = template.replace(token, value)
    if re.search(r"@[A-Z0-9_]+@", template):
        raise ValueError("unresolved template token")
    return template


def main() -> None:
    dest = Path(sys.argv[1])
    dest.mkdir(parents=True, exist_ok=True)
    rel = os.environ.get("PKGREL") or "1"
    if not re.fullmatch(r"[1-9][0-9]*", rel):
        raise ValueError("pkgrel must be a positive integer")
    tag = stable_tag()
    version = tag[1:]
    archive = dest / f"karere-{version}.tar.gz"
    source_sha = download_source(f"{UPSTREAM}/archive/refs/tags/{tag}.tar.gz", archive)

    with tarfile.open(archive, "r:gz") as tar:
        def read(name: str) -> str:
            member = tar.getmember(f"karere-{version}/{name}")
            if not member.isfile() or member.size > 2_000_000:
                raise ValueError(f"unexpected archive member: {name}")
            with tar.extractfile(member) as file:
                return file.read().decode("utf-8")

        manifest = read("packaging/io.github.tobagin.karere.yml")
        script = read("download-cef.sh")
        if not re.search(rf'^version = "{re.escape(version)}"$', read("Cargo.toml"), re.M):
            raise ValueError("tag and Cargo.toml versions disagree")
        if f"version: '{version}'" not in read("meson.build"):
            raise ValueError("tag and Meson versions disagree")

    cef_dir, cef_url, cef_sha = cef_metadata(manifest, script)
    recipe = render(TEMPLATE.read_text(), {
        "PKGVER": version, "PKGREL": rel,
        "SOURCE_SHA256": source_sha,
        "CEF_DIR": cef_dir, "CEF_URL": cef_url, "CEF_SHA256": cef_sha,
    })
    (dest / "PKGBUILD").write_text(recipe)
    print(f"Prepared Karere {version}-{rel}, CEF {cef_dir}")


if __name__ == "__main__":
    main()
