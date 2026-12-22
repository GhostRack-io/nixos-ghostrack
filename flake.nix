{
  description = "NixOS containers for GhostRack";

  inputs = {
    nixpkgs.url = "github:NixOS/nixpkgs/nixos-26.11";
    ghostd = {
      url = "github:GhostRack-io/ghostd";
      inputs.nixpkgs.follows = "nixpkgs";
    };
    radicle-ci = {
      url = "github:GhostRack-io/radicle-ci";
      inputs.nixpkgs.follows = "nixpkgs";
    };
  };

  outputs =
    {
      self,
      nixpkgs,
      ghostd,
      radicle-ci,
    }:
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

      # The Radicle CI node of the GhostRack CI app.
      nixosConfigurations.radicle-ci = nixpkgs.lib.nixosSystem {
        inherit system;
        modules = [
          self.nixosModules.ghostrack
          { nixpkgs.overlays = [ self.overlays.radicle ]; }
          radicle-ci.nixosModules.ci-node
          ./machines/radicle-ci.nix
        ];
      };

      # A Radicle Artifact node of the GhostRack CI app.
      nixosConfigurations.radicle-artifact = nixpkgs.lib.nixosSystem {
        inherit system;
        modules = [
          self.nixosModules.ghostrack
          radicle-ci.nixosModules.artifact-node
          ./machines/radicle-artifact.nix
        ];
      };

      # A renter-style app that shows its container's status and Nix state.
      nixosConfigurations.test-app = nixpkgs.lib.nixosSystem {
        inherit system;
        modules = [
          self.nixosModules.ghostrack
          ./machines/test-app/configuration.nix
          { system.configurationRevision = self.rev or self.dirtyRev or null; }
        ];
      };

      packages.${system}.imageTarball = self.nixosConfigurations.ghostrack.config.system.build.ghostrackTarball;

      checks.${system} = {
        radicle-seed = import ./tests/radicle-seed.nix {
          inherit (self.nixosConfigurations.radicle-seed) config pkgs;
          inherit (nixpkgs) lib;
        };
        monitor-node = import ./tests/monitor-node.nix {
          inherit (self.nixosConfigurations.radicle-seed) config pkgs;
          inherit (nixpkgs) lib;
        };
        monitor-node-ci = import ./tests/monitor-node.nix {
          inherit (self.nixosConfigurations.radicle-ci) config pkgs;
          inherit (nixpkgs) lib;
        };
        monitor-node-artifact = import ./tests/monitor-node.nix {
          inherit (self.nixosConfigurations.radicle-artifact) config pkgs;
          inherit (nixpkgs) lib;
        };
        radicle-ci = import ./tests/radicle-ci.nix {
          inherit (self.nixosConfigurations.radicle-ci) config pkgs;
          inherit (nixpkgs) lib;
        };
        radicle-artifact = import ./tests/radicle-artifact.nix {
          inherit (self.nixosConfigurations.radicle-artifact) config pkgs;
          inherit (nixpkgs) lib;
        };
      };
    };
}
