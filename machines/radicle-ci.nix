# The Radicle CI node of the GhostRack CI app. The app writes its key,
# configs and registration over its pinned link.
let
  pins = import ../radicle/pins.nix;
in
{
  services.ghostrack-ci-node.enable = true;
  services.ghostrack-monitor-node.enable = true;

  # nixpkgs marks radicle-node insecure for private repositories, whose
  # traffic between nodes is neither encrypted nor authenticated. This node
  # fetches public repositories only.
  nixpkgs.config.permittedInsecurePackages = [ "radicle-node-${pins.radicle-node.version}" ];

  system.stateVersion = "26.11";
}
