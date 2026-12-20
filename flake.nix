{
  description = "NixOS containers for GhostRack";

  inputs = {
    nixpkgs.url = "github:NixOS/nixpkgs/nixos-26.11";
    ghostd = {
      url = "github:GhostRack-io/ghostd";
      inputs.nixpkgs.follows = "nixpkgs";
    };
  };

  outputs =
    { self, nixpkgs, ghostd }:
    let
      system = "x86_64-linux";
    in
    {
      nixosModules.ghostrack =
        { pkgs, ... }:
        let
          guestSystem = pkgs.stdenv.hostPlatform.system;
        in
        {
          imports = [ ./modules/ghostrack.nix ];
          environment.systemPackages = [
            ghostd.packages.${guestSystem}.ghostd
          ];
        };

      # The Radicle packages at pinned versions, with our patches.
      overlays.radicle = import ./radicle/packages.nix;

      # A public Radicle seed with its website and search.
      nixosModules.radicle-seed = ./radicle/seed.nix;

      templates.app = {
        path = ./templates/app;
        description = "A NixOS service in a GhostRack container";
      };

      nixosConfigurations.ghostrack = nixpkgs.lib.nixosSystem {
        inherit system;
        modules = [
          self.nixosModules.ghostrack
          ./modules/image.nix
        ];
      };

      nixosConfigurations.radicle-seed = nixpkgs.lib.nixosSystem {
        inherit system;
        modules = [
          self.nixosModules.ghostrack
          self.nixosModules.radicle-seed
          ./machines/radicle-seed.nix
        ];
      };

      packages.${system}.imageTarball = self.nixosConfigurations.ghostrack.config.system.build.ghostrackTarball;

      checks.${system}.radicle-seed = import ./tests/radicle-seed.nix {
        inherit (self.nixosConfigurations.radicle-seed) config pkgs;
        inherit (nixpkgs) lib;
      };
    };
}
