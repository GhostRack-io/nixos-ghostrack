#!/usr/bin/env bash
set -euo pipefail

if [[ $# != 1 || ! $1 =~ ^[[:alnum:]_.:/-]+:[[:alnum:]_][[:alnum:]_.-]*$ || $1 = -* ]]; then
    echo "Usage: $0 NAME:TAG" >&2
    exit 2
fi

flake_dir=$(cd -- "$(dirname -- "$0")" && pwd -P)
output=$(nix --extra-experimental-features 'nix-command flakes' build --no-update-lock-file \
    --no-link --print-out-paths "path:$flake_dir#packages.x86_64-linux.imageTarball")
tarball="$output/tarball/nixos-ghostrack.tar.zst"

# Check the complete archive before allowing Podman to create the tag.
zstd --test -- "$tarball"
zstd --decompress --stdout -- "$tarball" | podman import \
    --os linux --arch amd64 \
    --change 'CMD ["/sbin/init"]' --change 'STOPSIGNAL SIGRTMIN+3' \
    - "$1"
