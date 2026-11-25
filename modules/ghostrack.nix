{ lib, ... }:
{
  boot.isContainer = true;
  boot.loader.initScript.enable = true;

  # The platform initializes eth0 and bind mounts its network configuration.
  networking = {
    hostName = "";
    useDHCP = false;
    dhcpcd.enable = false;
    useNetworkd = false;
    resolvconf.enable = false;
    firewall.enable = lib.mkDefault false;
  };
  systemd.network.enable = false;
  environment.etc.hosts.enable = false;

  # The platform writes root's authorized_keys before starting the guest.
  services.openssh = {
    enable = true;
    startWhenNeeded = false;
    settings = {
      PermitRootLogin = "prohibit-password";
      PasswordAuthentication = false;
      KbdInteractiveAuthentication = false;
    };
  };

  # Flake builds use the lock without carrying a nixpkgs checkout in the guest.
  nixpkgs.flake = {
    setNixPath = lib.mkDefault false;
    setFlakeRegistry = lib.mkDefault false;
  };

  nix.settings.experimental-features = [
    "nix-command"
    "flakes"
  ];
}
