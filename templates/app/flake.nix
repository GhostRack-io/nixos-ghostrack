{
  description = "A NixOS service in a GhostRack container";

  inputs = {
    ghostrack.url = "github:GhostRack-io/nixos-ghostrack";
    nixpkgs.follows = "ghostrack/nixpkgs";
  };

  outputs =
    { ghostrack, nixpkgs, ... }:
    {
      nixosConfigurations.app = nixpkgs.lib.nixosSystem {
        system = "x86_64-linux";
        modules = [
          ghostrack.nixosModules.ghostrack
          ./configuration.nix
        ];
      };
    };
}
