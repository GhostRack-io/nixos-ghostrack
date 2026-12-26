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
    {
      self,
      nixpkgs,
      ghostd,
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

      checks.${system}.monitor-node = import ./tests/monitor-node.nix {
        inherit (nixpkgs) lib;
        inherit
          (nixpkgs.lib.nixosSystem {
            inherit system;
            modules = [
              self.nixosModules.ghostrack
              {
                services.ghostrack-monitor-node.enable = true;
                system.stateVersion = "26.11";
              }
            ];
          })
          config
          pkgs
          ;
      };
    };
}
