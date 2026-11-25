{
  description = "NixOS containers for GhostRack";

  inputs.nixpkgs.url = "github:NixOS/nixpkgs/nixos-26.05";

  outputs =
    { self, nixpkgs }:
    let
      system = "x86_64-linux";
    in
    {
      nixosModules.ghostrack = ./modules/ghostrack.nix;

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

      packages.${system}.imageTarball = self.nixosConfigurations.ghostrack.config.system.build.ghostrackTarball;
    };
}
