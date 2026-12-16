#!/usr/bin/env python3
"""Build the lock candidate in a guest and prove its OCI image on the platform floor."""

import argparse
import base64
import datetime as dt
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import time
import urllib.request

from guests import STORE, build_and_prove_floor, check

SERIES = "nixos-26.11"
FALLBACK = "c9e3a3aecaf265ff23b612552b5111224ff7be6a"
SUPPORTED_THROUGH = dt.date(2027, 6, 30)
COMMIT = re.compile(r"[0-9a-f]{40}")
DIGEST = re.compile(r"sha256:[0-9a-f]{64}")
MAX_LOCK = 16 * 1024
MAX_IMAGE = 2 * 1024**3
NIXPKGS = {"type": "github", "owner": "NixOS", "repo": "nixpkgs"}
METADATA_TOKEN = os.environ.pop("NIXOS_METADATA_TOKEN", "")


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def read_limit(path, limit):
    with path.open("rb") as file:
        raw = file.read(limit + 1)
    check(0 < len(raw) <= limit, "the input must fit its size limit")
    return raw


def nixpkgs(raw):
    def unique_keys(pairs):
        obj = dict(pairs)
        check(len(obj) == len(pairs), "the flake lock repeats a key")
        return obj

    check(0 < len(raw) <= MAX_LOCK, "the flake lock exceeds its size bound")
    lock = json.loads(raw.decode(), object_pairs_hook=unique_keys)
    nodes = lock["nodes"]
    check(nodes[lock["root"]]["inputs"]["nixpkgs"] == "nixpkgs", "nixpkgs root changed")
    node = nodes["nixpkgs"]
    check(node["original"] == {**NIXPKGS, "ref": SERIES}, "nixpkgs input changed")
    pin = node["locked"]
    check(pin.keys() == NIXPKGS.keys() | {"rev", "narHash", "lastModified"}
          and all(pin[key] == value for key, value in NIXPKGS.items())
          and COMMIT.fullmatch(pin["rev"])
          and type(pin["lastModified"]) is int and 0 < pin["lastModified"] < 2**53
          and re.fullmatch(r"sha256-[A-Za-z0-9+/]{43}=", pin["narHash"]),
          "invalid nixpkgs descriptor")
    nar_hash = pin["narHash"].removeprefix("sha256-")
    check(base64.b64encode(base64.b64decode(nar_hash, validate=True)).decode() == nar_hash,
          "non-canonical nixpkgs hash")
    return lock, pin["rev"]


def check_lock(old, new, upstream):
    previous, original = nixpkgs(old)
    candidate, revision = nixpkgs(new)
    check(revision == upstream and (original != upstream or old == new),
          "the candidate did not keep the exact resolved nixpkgs pin")
    previous["nodes"]["nixpkgs"]["locked"] = candidate["nodes"]["nixpkgs"]["locked"]
    check(previous == candidate, "the candidate changed more than nixpkgs.locked")


def github(repo, path):
    check(repo == "NixOS/nixpkgs", "unexpected metadata repository")
    headers = {"Accept": "application/vnd.github+json", "User-Agent": "GhostRack-container-images"}
    request = urllib.request.Request(f"https://api.github.com/repos/{repo}/{path}", headers=headers)
    if METADATA_TOKEN:
        request.add_unredirected_header("Authorization", f"Bearer {METADATA_TOKEN}")
    with urllib.request.urlopen(request, timeout=30) as response:
        maximum = 2 * 1024**2
        raw = response.read(maximum + 1)
    check(len(raw) <= maximum, "GitHub response exceeded its size bound")
    return json.loads(raw)


def verify_ahead(previous, target):
    comparison = github("NixOS/nixpkgs", f"compare/{previous}...{target}?per_page=1")
    check(comparison["status"] == "ahead" and comparison["ahead_by"] > 0
          and comparison["behind_by"] == 0 and comparison["merge_base_commit"]["sha"] == previous,
          "the nixpkgs pin is not an ancestor of the target")


def blob_path(layout, digest):
    check(DIGEST.fullmatch(digest), "invalid OCI content digest")
    return layout / "blobs" / "sha256" / digest.removeprefix("sha256:")


def inspect_layout(layout):
    index = json.loads(read_limit(layout / "index.json", MAX_LOCK))
    manifest_desc, = index["manifests"]
    digest = manifest_desc["digest"]
    raw = read_limit(blob_path(layout, digest), MAX_LOCK)
    check("sha256:" + sha(raw) == digest and len(raw) == manifest_desc["size"],
          "the manifest differs from its descriptor")
    manifest = json.loads(raw)
    layers = manifest["layers"]
    check(1 <= len(layers) <= 8 and manifest["schemaVersion"] == 2, "unexpected manifest shape")
    contents = [manifest_desc, manifest["config"], *layers]
    total = 0
    for blob in contents:
        path = blob_path(layout, blob["digest"])
        size = blob["size"]
        check(type(size) is int and 0 < size <= MAX_IMAGE and path.stat().st_size == size,
              "the OCI blob differs from its size")
        with path.open("rb") as file:
            check("sha256:" + hashlib.file_digest(file, "sha256").hexdigest() == blob["digest"],
                  "the OCI blob differs from its digest")
        total += size
    check(total <= MAX_IMAGE, "the OCI image exceeds its size cap")
    cfg = json.loads(read_limit(blob_path(layout, manifest["config"]["digest"]), MAX_LOCK))
    check(cfg["architecture"] == "amd64" and cfg["os"] == "linux"
          and cfg["config"]["Cmd"] == ["/sbin/init"] and not cfg["config"].get("Entrypoint")
          and cfg["config"]["StopSignal"] in ("SIGRTMIN+3", "37"), "the OCI process differs from stock")
    return digest, layers, total


def build(kernel, work, archive, proof):
    today = dt.datetime.now(dt.timezone.utc).date()
    check(today <= SUPPORTED_THROUGH, "the series and fallback support window ended")
    check(os.access("/dev/kvm", os.R_OK | os.W_OK), "the floor proof requires read/write KVM")
    source = Path(__file__).resolve().parents[2]
    base = subprocess.check_output(["git", "-C", source, "rev-parse", "HEAD"], text=True, timeout=10).strip()
    check(COMMIT.fullmatch(base), "invalid public base")
    old = read_limit(source / "flake.lock", MAX_LOCK)
    _, previous = nixpkgs(old)
    upstream = github("NixOS/nixpkgs", f"git/ref/heads/{SERIES}")["object"]["sha"]
    check(COMMIT.fullmatch(upstream), "invalid upstream head")
    if previous != upstream:
        verify_ahead(previous, upstream)
    with (kernel / "SHA256SUMS").open("rb") as sums:
        subprocess.run(["sha256sum", "--strict", "--check"], cwd=kernel, stdin=sums, timeout=45, check=True)
    (work / "kernel").symlink_to(kernel, target_is_directory=True)
    try:
        build_and_prove_floor(work, base, upstream, previous, FALLBACK, time.monotonic() + 75 * 60,
                              inspect_layout, lambda lock: check_lock(old, lock, upstream), verify_ahead)
    except Exception:
        for name in ("builder.failure", "floor.failure"):
            failure = work / name
            if failure.is_file():
                print(read_limit(failure, 4096).decode(errors="replace"), flush=True)
        raise

    digest, _, _ = inspect_layout(work / "oci")
    subprocess.run(["skopeo", "copy", "--preserve-digests", f"oci:{work / 'oci'}",
                    f"oci-archive:{archive}"], timeout=300, check=True)
    manifest = subprocess.check_output(["skopeo", "inspect", "--raw", f"oci-archive:{archive}"], timeout=60)
    check("sha256:" + sha(manifest) == digest, "the output archive changed the floor-tested digest")
    lock = read_limit(work / "flake.lock", MAX_LOCK)
    version = read_limit(work / "version", 128).decode().strip()
    system = read_limit(work / "system", 256).decode().strip()
    check(re.fullmatch(r"26\.11[.][0-9A-Za-z.+-]{1,89}", version) and STORE.fullmatch(system),
          "the tested system has an invalid version or store path")
    proof.write_text(json.dumps({"slug": SERIES, "digest": digest, "nixos_version": version,
                                 "system": system, "public_base": base, "upstream_revision": upstream,
                                 "lock_base64": base64.b64encode(lock).decode(), "lock_sha256": sha(lock)}))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--kernel", type=Path, required=True)
    parser.add_argument("--work", type=Path, required=True)
    parser.add_argument("--archive", type=Path, required=True)
    parser.add_argument("--proof", type=Path, required=True)
    args = parser.parse_args()
    args.work.mkdir()
    check(shutil.disk_usage(args.work).free >= 40 * 1024**3, "the build and floor proof need 40 GiB")
    build(args.kernel.resolve(strict=True), args.work.resolve(), args.archive.resolve(), args.proof.resolve())
