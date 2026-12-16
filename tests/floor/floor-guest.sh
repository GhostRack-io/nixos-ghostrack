#!/usr/bin/env bash
# Exercise the same room, switching, pruning and GC routines as the guest's
# deployment agent, against a local cache served by the verified build.
set -euo pipefail
mode=$1 expected=$2
[[ $expected =~ ^/nix/store/[0-9a-z]{32}-[A-Za-z0-9._+-]+$ ]]
[[ $(readlink -e /run/current-system) == "$expected" ]]
nix-store --check-validity "$expected"
nix --offline store info --store daemon >/dev/null
ghostd --version
systemctl is-system-running --wait
for unit in nix-daemon.socket nix-daemon.service ghostrack-deploy.service; do
    systemctl is-active --quiet "$unit"
done
systemctl is-enabled --quiet fstrim.timer
systemctl is-active --quiet fstrim.timer
[[ ! -e /nix-path-registration ]]
[[ $(cat /sys/class/block/vda/size) == 8388608 ]]
awk '$1=="MemTotal:" {found=($2>=200000 && $2<262144)} END{exit !found}' /proc/meminfo
if grep -Eq '(^|[[:space:]])(ssse3|sse4_2|avx)([[:space:]]|$)' /proc/cpuinfo; then
    printf 'The floor guest CPU exposes instructions above x86-64-v1\n' >&2
    exit 1
fi

measure() {
    read -r free block inodes < <(stat -f -c '%a %S %d' /nix/store)
    (( free * block >= 256 * 1024 * 1024 && inodes >= 20000 ))
}
measure
if [[ $mode == restarted ]]; then
    systemctl is-active --quiet hello.service
    [[ $(readlink -e /run/booted-system) == "$expected" ]]
    exit
fi
port=$3
[[ $port =~ ^[0-9]+$ ]]
shift 3
export GHOSTRACK_CORE_ORIGIN='' GHOSTRACK_APP_ORIGIN=''
export RUNTIME_DIRECTORY=/run/ghostrack-floor STATE_DIRECTORY=/run/ghostrack-floor
mkdir -p "$RUNTIME_DIRECTORY"
# shellcheck source=modules/deploy-agent.sh
. "$RUNTIME_DIRECTORY/deploy-agent.sh"
booted=$(readlink -e /run/booted-system)
[[ $booted == "$expected" ]]
monitor_parent=$$
(
    while measure; do sleep 0.5; done
    kill -TERM "$monitor_parent"
) &
monitor=$!
trap 'kill "$monitor" 2>/dev/null || true' EXIT
cache=http://127.0.0.1:$port
: >"$RUNTIME_DIRECTORY/netrc"
index=0
for new in "$@"; do
    store_path "$new"
    old=$(readlink -e "$profile")
    ln -sfn "$old" "$old_gcroot"
    if (( index == 1 )); then
        fallocate -l 800M /var/tmp/kept-image-pressure
    fi
    make_room "$cache"
    nix copy --from "$cache" --to local --option require-sigs false --option substituters '' -- "$new"
    nix-store --check-validity "$new"
    ln -sfn "$new" "$new_gcroot"
    run_switch "$new" test
    [[ $(readlink -e "$current_system") == "$new" && $(readlink -e "$profile") == "$old" ]]
    nix-env --profile "$profile" --set "$new"
    run_switch "$new" switch
    converged "$new"
    [[ $(readlink -e /run/booted-system) == "$booted" ]]
    nix --offline store info --store daemon >/dev/null
    for unit in hello.service nix-daemon.socket nix-daemon.service ghostrack-deploy.service; do
        systemctl is-active --quiet "$unit"
    done
    clear_roots
    prune_generations
    collect_garbage
    measure
    index=$((index + 1))
done
[[ $index == 2 ]]
