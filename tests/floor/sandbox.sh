# Verify the daemon and exercise its actual local builder sandbox.
verify_nix_sandbox() {
    local reference=$1 nonce sentinel group builder
    nix --version
    systemctl is-active nix-daemon.service
    nix --offline store info --store daemon
    nix config show --json | jq -e '
        .sandbox.value == true and ."sandbox-fallback".value == false
        and ."build-users-group".value == "nixbld"
    ' >/dev/null
    test ! -e /homeless-shelter
    nonce=$(cat /proc/sys/kernel/random/uuid)
    sentinel=/etc/ghostrack-nix-sandbox-$nonce
    printf 'visible outside the Nix sandbox\n' >"$sentinel"
    chmod 0644 "$sentinel"
    group=$(getent group nixbld)
    builder=${group##*:}
    runuser -u "${builder%%,*}" -- test -r "$sentinel"
    nix build --store daemon --no-link --no-update-lock-file --impure \
        --option sandbox true --option sandbox-fallback false --option builders '' --expr "
        let pkgs = (builtins.getFlake \"$reference\").inputs.nixpkgs.legacyPackages.x86_64-linux;
        in pkgs.runCommand \"ghostrack-sandbox-probe\" {
            preferLocalBuild = true;
            allowSubstitutes = false;
        } ''
            if test -e '$sentinel'; then
                echo 'Nix builder can see the host sentinel' >&2
                exit 1
            fi
            touch \"\$out\"
        ''
    "
    unlink "$sentinel"
}
