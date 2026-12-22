#!/usr/bin/env bash
set -euo pipefail
export PATH=/nix/var/nix/profiles/default/bin:$PATH
base=$1 target=$2 original=$3 fallback=$4
scratch=/var/tmp/ghostrack-kept
public=https://github.com/GhostRack-io/nixos-ghostrack.git
[[ $base =~ ^[0-9a-f]{40}$ && $target =~ ^[0-9a-f]{40}$ && $original =~ ^[0-9a-f]{40}$ ]]
[[ -z $fallback || $fallback =~ ^[0-9a-f]{40}$ ]]
mkdir -p -- "$scratch"/{git,previous,candidate,result}
cd "$scratch"
git -C git init -q
git -C git -c core.hooksPath=/dev/null fetch --depth 1 --no-tags "$public" "$base"
[[ $(git -C git rev-parse FETCH_HEAD) == "$base" ]]
git -C git archive "$base" | tar -x -C previous
cp -a previous/. candidate/

verify_nix_sandbox "path:$scratch/previous"
if [[ $target != "$original" ]]; then
    # The hosted controller already resolved the supported branch. Fetch its
    # exact commit here so the isolated guest never resolves the branch again.
    pin=$(nix flake metadata --json --no-write-lock-file "github:NixOS/nixpkgs/$target" |
        jq -ce --arg target "$target" '
            .locked | select(.type == "github" and .owner == "NixOS" and .repo == "nixpkgs" and .rev == $target)
            | {lastModified, narHash, owner, repo, rev, type}
        ')
    jq --argjson pin "$pin" '.nodes.nixpkgs.locked = $pin' previous/flake.lock > candidate/flake.lock
fi
verify_tree() {
    local changes status=0
    changes=$(LC_ALL=C diff --no-dereference -qr previous candidate) || status=$?
    (( status <= 1 ))
    if [[ $target == "$original" ]]; then
        [[ -z $changes ]]
    else
        [[ $changes == 'Files previous/flake.lock and candidate/flake.lock differ' ]]
    fi
}
verify_tree
test "$(jq -er '.nodes.nixpkgs.locked.rev' candidate/flake.lock)" = "$target"
build=(nix build --log-format raw --no-link --print-out-paths --option sandbox true
       --option sandbox-fallback false --option builders '' --max-jobs 4 --cores 4)
out=$("${build[@]}" --no-update-lock-file "path:$scratch/candidate#packages.x86_64-linux.imageTarball")
archive=$out/tarball/nixos-ghostrack.tar.zst
test -s "$archive"
test "$(stat -c %s -- "$archive")" -le $((2 * 1024 ** 3))
zstd --test -- "$archive"
zstd -dc -- "$archive" | tar -tvf - | awk '
    /\/bin\/ghostd( -> |$)/ { ghostd=1 }
    /(^|[[:space:]])(\.\/)?sbin\/init -> \/nix\/store\// {
        if (boot_system == "") { boot_system=$NF; sub(/\/init$/, "", boot_system) }
    }
    END { if (!ghostd || !length(boot_system)) exit 1; print boot_system }
' >result/system
test -s result/system
nix eval --no-update-lock-file --raw \
    "path:$scratch/candidate#nixosConfigurations.ghostrack.config.system.nixos.version" >result/version
# The machine configurations pin their own package versions through package
# arguments. Evaluating them catches a nixpkgs change that drops one.
machines=(radicle-seed radicle-ci radicle-artifact)
for machine in "${machines[@]}"; do
    nix eval --no-update-lock-file --raw \
        "path:$scratch/candidate#nixosConfigurations.$machine.config.system.build.toplevel.drvPath" >/dev/null
done
cp -- candidate/flake.lock candidate/modules/deploy-agent.sh result/
if ! command -v podman >/dev/null; then
    apt-get update -q
    apt-get install -y -q --no-install-recommends podman
fi
bash candidate/build-image.sh localhost/ghostrack-kept:tested
podman save --quiet --format oci-dir --output result/oci localhost/ghostrack-kept:tested
test ! -e /homeless-shelter

# Override only the template's flake reference. Each template follows the
# exact lock in its local tree; neither looks at moving public main.
app() {
    local tree=$1
    shift
    "${build[@]}" --no-write-lock-file --override-input ghostrack "path:$scratch/$tree" "$@" \
        "path:$scratch/$tree/templates/app#nixosConfigurations.app.config.system.build.toplevel"
}
candidate=$(app candidate)
previous=$(app previous)
if [[ $candidate == "$previous" ]]; then
    [[ -n $fallback ]] || { printf 'distinct fallback revision is required\n' >&2; exit 1; }
    previous=$(app previous --override-input ghostrack/nixpkgs "github:NixOS/nixpkgs/$fallback")
    printf '%s\n' "$fallback" >result/fallback
fi
[[ $candidate != "$previous" ]]
printf '%s\n%s\n' "$candidate" "$previous" >result/closures
nix copy --to "file://$scratch/result/cache" -- "$candidate" "$previous"
verify_tree
cmp -- candidate/flake.lock result/flake.lock
