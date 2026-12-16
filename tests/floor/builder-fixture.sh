# Fetch the verified public Debian builder image used by the NixOS checks.

nixos_builder_fixture() ( # CACHE SCRATCH [EXISTING_IMAGE]
    set -euo pipefail
    local cache=$1 work=$2 base=${3:-}
    local fixture_url=https://images.ghostrack.io/debian/13/ghostrack-builder/20261206-1/ghostrack-builder-amd64.qcow2
    local fixture_sha=bfec46ece1b6f42d68f27dc8c2cf1cea37395552eb820aac1608f9e05b9a4477
    local fixture_bytes=1468943872
    verify_fixture() {
        [[ -f $1 && -r $1 ]] && [[ $(sha256sum <"$1") == "$fixture_sha  -" ]]
    }
    if [[ -n $base ]]; then
        base=$(realpath -e -- "$base")
        verify_fixture "$base" || { printf 'Builder fixture SHA-256 differs\n' >&2; exit 1; }
    else
        mkdir -p -- "$cache"
        base=$cache/builder-$fixture_sha.qcow2
        (
            flock --exclusive --wait 180 9
            if ! verify_fixture "$base"; then
                curl --disable --fail --silent --show-error --location --proto '=https' --proto-redir '=https' \
                    --connect-timeout 15 --max-time 180 --max-filesize "$fixture_bytes" \
                    --output "$work/builder.qcow2" "$fixture_url"
                verify_fixture "$work/builder.qcow2" || { printf 'Builder fixture SHA-256 differs\n' >&2; exit 1; }
                mv -Tf -- "$work/builder.qcow2" "$base"
            fi
        ) 9>"$cache/fixture.lock"
    fi
    printf '%s\n' "$base"
)
