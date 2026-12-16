"""Publish only the exact lock admitted by the primary for this stock run."""

import base64
import datetime as dt
import hashlib
import json
import os
from pathlib import Path
import re
import resource
import subprocess
import sys
import tempfile

REPOSITORY = "https://github.com/GhostRack-io/nixos-ghostrack.git"
API = "https://api.ghostrack.io"
MAIN = "refs/heads/main"
MAX_LOCK = 16 * 1024
AUTHOR = "GhostRack NixOS Publisher"
EMAIL = "nixos-publisher@users.noreply.github.com"
COMMIT = re.compile(r"[0-9a-f]{40}")
SERIES = re.compile(r"nixos-[0-9]{2}\.(05|11)")
UUID = re.compile(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}")


class PublicationError(Exception):
    pass


def require(condition, message):
    if not condition:
        raise PublicationError(message)


def unique_object(pairs):
    result = {}
    for key, value in pairs:
        require(key not in result, "a lock object repeats a key")
        result[key] = value
    return result


def parse_lock(raw, series):
    require(0 < len(raw) <= MAX_LOCK, "a lock is outside the allowed size")
    lock = json.loads(raw.decode("utf-8"), object_pairs_hook=unique_object)
    require(lock["nodes"][lock["root"]]["inputs"]["nixpkgs"] == "nixpkgs",
            "unexpected root nixpkgs input")
    node = lock["nodes"]["nixpkgs"]
    github = {"owner": "NixOS", "repo": "nixpkgs", "type": "github"}
    require(node["original"] == {**github, "ref": series}, "unexpected NixOS input")
    locked = node["locked"]
    require(locked.keys() == github.keys() | {"rev", "narHash", "lastModified"}
            and all(locked[key] == value for key, value in github.items())
            and COMMIT.fullmatch(locked["rev"])
            and type(locked["lastModified"]) is int
            and 0 < locked["lastModified"] < 2**53,
            "invalid locked nixpkgs descriptor")
    encoded = locked["narHash"].removeprefix("sha256-")
    require(len(encoded) + 7 == len(locked["narHash"]) and len(encoded) == 44,
            "invalid locked store hash")
    digest = base64.b64decode(encoded, validate=True)
    require(len(digest) == 32 and base64.b64encode(digest).decode() == encoded,
            "invalid locked store hash")
    return lock, locked


def verify_lock(old, new, series, revision):
    previous, original = parse_lock(old, series)
    candidate, replacement = parse_lock(new, series)
    require(replacement["rev"] == revision, "the candidate names another upstream revision")
    previous["nodes"]["nixpkgs"]["locked"] = replacement
    require(json.dumps(candidate, sort_keys=True) == json.dumps(previous, sort_keys=True),
            "the lock changed outside the nixpkgs pin")
    require(original["rev"] != replacement["rev"] or old == new,
            "an unchanged upstream revision must keep the exact original lock")


def run(args, *, cwd, env, data=None, allow=(0,), seconds=30):
    result = subprocess.run(args, input=data, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                            cwd=cwd, env=env, timeout=seconds, check=False)
    require(result.returncode in allow, f"{Path(args[0]).name} {args[1]} failed ({result.returncode})")
    return result


class Publisher:
    def __init__(self, cwd, repository, ghost, cli_env, git_env):
        self.cwd, self.repository, self.ghost = cwd, repository, ghost
        self.cli_env, self.git_env = cli_env, git_env

    def git(self, *args, data=None, allow=(0,), seconds=30, extra_env=None):
        return run(["git", "-c", "core.hooksPath=/dev/null", "-c", "credential.helper=", *args],
                   cwd=self.cwd, env=self.git_env | (extra_env or {}), data=data, allow=allow, seconds=seconds)

    def call(self, *args, data=None):
        result = run([self.ghost, "--json", "image-refresh", *args], cwd=self.cwd, env=self.cli_env, data=data)
        require(len(result.stdout) <= 16 * 1024, "primary receipt exceeds its size bound")
        return json.loads(result.stdout)

    def read(self, run_id):
        state = self.call("kept-receipt", run_id)
        receipt = state["receipt"]
        require(receipt["run_id"] == run_id and state["generation"] == receipt["source"]["generation"]
                and type(receipt["source"]["generation"]) is int and receipt["source"]["generation"] > 0
                and type(receipt["stock_revision"]) is int and receipt["stock_revision"] > 0
                and receipt["stock_committed_at"], "the primary returned another receipt")
        if receipt["phase"] == "pending":
            require(state["stock"] == receipt["entry"] and
                    receipt["entry"]["reference"] == "ghcr.io/ghostrack-io/nixos@" + receipt["source"]["digest"],
                    "the receipt is not the current stock entry")
        return state, receipt

    def resolve(self, run_id, receipt, outcome, head):
        data = json.dumps({"generation": receipt["source"]["generation"],
                           "outcome": outcome, "public_commit": head}).encode()
        decision_key = f"git-{run_id}-{outcome}-{head}"
        answer = self.call("resolve-kept", run_id, "--file", "-", "--idempotency-key", decision_key, data=data)
        require(answer["phase"] == outcome and answer["public_commit"] == head,
                "the primary did not record the public outcome")

    def head(self):
        # Full ancestry is needed to distinguish a competing update from a
        # retry after our deterministic commit. Transfer is filtered to
        # commit/tree objects, time-bounded and subject to the file cap.
        self.git("fetch", "--no-tags", "--filter=blob:none", "origin",
                 f"+{MAIN}:refs/remotes/origin/main", seconds=60)
        head = self.git("rev-parse", "refs/remotes/origin/main").stdout.decode().strip()
        require(COMMIT.fullmatch(head), "invalid public main commit")
        return head

    def expected_commit(self, source, stamp, lock):
        base = source["public_base"]
        old_size = int(self.git("cat-file", "-s", f"{base}:flake.lock").stdout)
        require(0 < old_size <= MAX_LOCK, "base lock exceeds its size bound")
        old_lock = self.git("cat-file", "blob", f"{base}:flake.lock").stdout
        verify_lock(old_lock, lock, source["slug"], source["upstream_revision"])
        if old_lock == lock:
            return base
        self.git("read-tree", f"{base}^{{tree}}")
        blob = self.git("hash-object", "-w", "--stdin", data=lock).stdout.decode().strip()
        mode = self.git("ls-tree", base, "--", "flake.lock").stdout.decode().split()[0]
        require(mode == "100644", "unexpected base lock mode")
        self.git("update-index", "--cacheinfo", f"{mode},{blob},flake.lock")
        tree = self.git("write-tree").stdout.decode().strip()
        time = dt.datetime.fromisoformat(stamp)
        require(time.utcoffset() == dt.timedelta(0) and time.microsecond == 0,
                "invalid stock receipt timestamp")
        identity = {"GIT_AUTHOR_NAME": AUTHOR, "GIT_AUTHOR_EMAIL": EMAIL,
                    "GIT_COMMITTER_NAME": AUTHOR, "GIT_COMMITTER_EMAIL": EMAIL,
                    "GIT_AUTHOR_DATE": time.isoformat(), "GIT_COMMITTER_DATE": time.isoformat()}
        message = f"Refresh nixpkgs to {source['upstream_revision']}\n".encode()
        return self.git("-c", "commit.gpgsign=false", "-c", "i18n.commitEncoding=utf-8",
                        "commit-tree", tree, "-p", base, data=message, extra_env=identity).stdout.decode().strip()

    def publish(self, run_id, lock, push_env=None):
        require(UUID.fullmatch(run_id), "invalid run UUID")
        _, receipt = self.read(run_id)
        source = receipt["source"]
        require(SERIES.fullmatch(source["slug"]) and COMMIT.fullmatch(source["public_base"])
                and COMMIT.fullmatch(source["upstream_revision"]), "invalid source in the stock receipt")
        require(hashlib.sha256(lock).hexdigest() == source["lock_sha256"], "lock hash differs from the stock receipt")
        if receipt["phase"] in ("published", "superseded", "recovered"):
            return receipt["phase"]
        require(receipt["phase"] == "pending", "the stock receipt is not ready to publish")
        self.git("init", "-q")
        self.git("remote", "add", "origin", self.repository)
        head = self.head()
        base = source["public_base"]
        # Fetching main includes every commit in its ancestry. If the base
        # is absent after an independent rewrite, so is any commit with
        # that base as a parent.
        if self.git("cat-file", "-e", f"{base}^{{commit}}", allow=(0, 1, 128)).returncode != 0:
            require(head != base, "the recorded public base could not be read")
            self.resolve(run_id, receipt, "superseded", head)
            return "superseded"
        expected = self.expected_commit(source, receipt["stock_committed_at"], lock)
        published = head == expected or (expected != base and self.git(
            "merge-base", "--is-ancestor", expected, head, allow=(0, 1)).returncode == 0)
        if published:
            self.resolve(run_id, receipt, "published", expected)
            return "published"
        if head != base:
            self.resolve(run_id, receipt, "superseded", head)
            return "superseded"
        state, latest = self.read(run_id)
        managed = state["managed"]
        require(latest == receipt and state["auto_publish"] is True and managed
                and managed["slug"] == source["slug"]
                and dt.datetime.now(dt.timezone.utc).date() <= dt.date.fromisoformat(managed["supported_through"]),
                "the primary paused publication, changed its receipt or the support window ended")
        # The candidate is a direct child of base. An exact lease also
        # rejects a concurrent rollback to an ancestor of base.
        self.git("push", f"--force-with-lease={MAIN}:{base}", "origin", f"{expected}:{MAIN}",
                 extra_env=push_env, seconds=60)
        self.resolve(run_id, receipt, "published", expected)
        return "published"


def main():
    require(os.environ.get("GITHUB_REF") == MAIN
            and os.environ.get("GITHUB_REPOSITORY") == "GhostRack-io/nixos-ghostrack",
            "unexpected GitHub repository or ref")
    run_id = os.environ["RUN_ID"]
    encoded = os.environ.pop("LOCK_BASE64")
    require(len(encoded) <= ((MAX_LOCK + 2) // 3) * 4, "the encoded lock exceeds its size bound")
    lock = base64.b64decode(encoded, validate=True)
    require(0 < len(lock) <= MAX_LOCK and base64.b64encode(lock).decode() == encoded,
            "the lock is not in canonical base64")
    seed = os.environ.pop("PUBLISHER_SEED")
    token = os.environ.pop("GITHUB_TOKEN")
    require(0 < len(seed) <= 4096 and 0 < len(token) <= 4096, "publisher credentials are missing or invalid")
    resource.setrlimit(resource.RLIMIT_FSIZE, (128 * 1024**2, 128 * 1024**2))
    os.umask(0o077)
    with (tempfile.TemporaryDirectory(prefix="ghostrack-lock-", dir=os.environ["RUNNER_TEMP"]) as temp,
          tempfile.TemporaryDirectory(prefix="ghostrack-publisher-", dir="/dev/shm") as secrets):
        directory = Path(temp)
        seed_path = Path(secrets) / "seed"
        seed_path.write_text(seed.rstrip("\n") + "\n", encoding="utf-8")
        askpass = directory / "askpass"
        askpass.write_text(
            '#!/bin/sh\ncase "$1" in *Username*) printf "%s\\n" x-access-token ;; '
            '*Password*) printf "%s\\n" "$GITHUB_TOKEN" ;; *) exit 1 ;; esac\n', encoding="utf-8",
        )
        askpass.chmod(0o700)
        env = {"HOME": temp, "PATH": "/usr/bin:/bin", "LC_ALL": "C"}
        cli_env = env | {"GHOST_SEED_FILE": str(seed_path), "GHOST_API_URL": API}
        git_env = env | {"GIT_TERMINAL_PROMPT": "0", "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": "/dev/null"}
        binary = Path(os.environ["RUNNER_TEMP"]) / "kept-cli" / "bin" / "ghost"
        publisher = Publisher(directory, REPOSITORY, str(binary), cli_env, git_env)
        outcome = publisher.publish(run_id, lock, {"GIT_ASKPASS": str(askpass), "GITHUB_TOKEN": token})
        print(f"Public NixOS lock {run_id}: {outcome}")


if __name__ == "__main__":
    try:
        main()
    except (PublicationError, KeyError, ValueError, TypeError, OSError, subprocess.SubprocessError):
        # Never expose command stderr, paths, secret material or dispatch input.
        sys.exit("NixOS lock publication stopped. Check the pending primary receipt and public main.")
