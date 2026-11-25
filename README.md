# NixOS on GhostRack

Build a NixOS configuration for a GhostRack container. This flake provides
a guest module, a starter app, and the source for the base container image.
The stock image and managed deployments are still in development.

## Start an app

You’ll need x86-64 Linux and Nix with flakes enabled.

```sh
mkdir my-app
cd my-app
nix flake init -t github:GhostRack-io/nixos-ghostrack#app
nix build .#nixosConfigurations.app.config.system.build.toplevel
```

Edit `configuration.nix` to add your packages and systemd services. The
example writes “Hello from GhostRack” to the systemd journal at startup.
Keep `flake.lock` with your app to build from the same inputs again.

The [guest module](modules/ghostrack.nix) uses the network settings and root
SSH keys supplied by GhostRack.

## Build the base image locally

The build script needs Nix, Zstandard, and Podman.

```sh
git clone https://github.com/GhostRack-io/nixos-ghostrack.git
cd nixos-ghostrack
./build-image.sh localhost/nixos-ghostrack:dev
```

The script puts the Linux/amd64 image in your local Podman storage. If you
only need the root filesystem, `nix build .#imageTarball` produces
`result/tarball/nixos-ghostrack.tar.zst`.

## License

The flake source is available under [MIT](LICENSE-MIT) or
[Apache 2.0](LICENSE-APACHE), at your option. Packages in the image are
provided under their respective licenses.
