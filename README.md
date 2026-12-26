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
SSH keys supplied by GhostRack. It installs `ghostd` from its locked
flake. `ghostd` starts on the first connection over SSH.

## Deploy

The guest module runs the GhostRack deployment agent. Keep the module in
each configuration you deploy. The agent starts after store registration
and networking. It uses the container's root-only identity, checks Nix cache
signatures, and tests the new system before changing the boot profile. Run
these commands from the local app flake directory.

```sh
ghost nixos diff "$INSTANCE" --configuration app
ghost nixos deploy "$INSTANCE" --configuration app
ghost nixos rollback "$INSTANCE" "$GENERATION"
```

## Test app

`nixosConfigurations.test-app` serves its container's status and Nix state
on port 80: the current and booted systems, generations, closure, versions,
substituters and the deploy agent's unit state. The same data is at
`/nix.json`. The page and JSON refresh once a minute and are public: they
show substituter hosts and the names of trusted keys, nothing secret.

```sh
ghost nixos deploy "$INSTANCE" --flake github:GhostRack-io/nixos-ghostrack#test-app
```

Give the container an HTTP proxy name that points at guest port 80. On a
shared-IP container, forward a public port to guest port 80 first, for
example `ghost instance ports "$INSTANCE" set 2941=80`, and route to that
port. The renderer's tests run with
`python3 -I -m unittest discover -s tests/test-app`.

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

### Stock release floor proof

The [container-images CI](https://github.com/GhostRack-io/container-images) runs
`tests/floor/run.py` from the exact public base it fetched. It builds the lock
candidate in a disposable KVM builder and tests its OCI layers with the signed
platform kernel on a 256 MiB, 4 GiB, x86-64-v1 guest. It emits the exact
OCI archive and lock evidence for that release. The existing lock publisher
runs after the platform commits the candidate to stock.
