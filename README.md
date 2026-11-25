# NixOS containers for GhostRack

This flake provides the GhostRack guest module, an app template and a base
root filesystem for Linux/amd64. The module uses the networking and root SSH
keys supplied by the container platform. The template follows this flake's
nixpkgs input. Flake builds use their lock file. The guest module defaults
`nixpkgs.flake.setNixPath` and `nixpkgs.flake.setFlakeRegistry` to `false`
to keep the nixpkgs source checkout off the guest disk. Configurations that
need the pinned `NIX_PATH` or registry entry can enable the corresponding option.

Build the locked filesystem with `nix build --no-update-lock-file .#imageTarball`.
The output contains `tarball/nixos-ghostrack.tar.zst`. With Nix, Zstandard and
Podman installed, `./build-image.sh localhost/nixos-ghostrack:dev` builds and
imports one local image layer with `/sbin/init` and `SIGRTMIN+3`.

## Stock-image integration

Stage the candidate under an independent registry digest and candidate
manifest for operator testing. The GhostRack refresh publisher automatically
imports releases from the public stock-image build matrix. Obtain branding
and release approval before merging a NixOS entry into that matrix.

The stock-image build should pin a commit of this flake, build its locked
`imageTarball` in the Linux/amd64 matrix and import it as one layer. Check
`/sbin/init`, the pre-boot root account and home, store registration and OCI
metadata. Use the stock interface-3 kernel and KVM to verify base x86-64
at 256 MiB and the smallest guest-visible ext4 root. Check clean systemd,
platform networking, SSH with the supplied key, per-instance identities and
a graceful signal-37 stop. Use Nix store and systemd checks to exercise
activation, rollback and restarts of the same disk. Measure free blocks and
inodes after activating a changed configuration.

Refresh this flake's nixpkgs lock during the stock-image refresh cycle. Review
and test the new lock before publishing the resulting image. Confirm that the
locked NixOS release is still supported.

## License

The flake source is available under [MIT](LICENSE-MIT) or
[Apache 2.0](LICENSE-APACHE), at your option. Packages in the image are
provided under their respective licenses.
