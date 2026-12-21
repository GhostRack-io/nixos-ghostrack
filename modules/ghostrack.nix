{ config, lib, pkgs, ... }:
{
  imports = [
    ./deploy.nix
    ./monitor-node.nix
    ./register-store.nix
  ];

  # The platform deploys and reinstalls through this agent.
  services.ghostrack-deploy.enable = lib.mkDefault true;

  boot.isContainer = true;
  boot.loader.initScript.enable = true;

  services.fstrim = {
    enable = lib.mkDefault true;
    interval = lib.mkDefault "daily";
  };
  systemd.timers = lib.mkIf config.services.fstrim.enable {
    fstrim = {
      description = lib.mkDefault "Discard unused filesystem blocks";
      timerConfig = {
        RandomizedDelaySec = lib.mkDefault "100min";
        Persistent = lib.mkDefault true;
      };
    };
  };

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

  # Use the stock login profile in the image and in switched configurations.
  environment.etc."profile.d/ghostrack-network.sh".source = ./guest-login.sh;
  systemd.tmpfiles.rules = [
    "C- /run/ghostrack-instance-id 0444 root root - /sys/class/dmi/id/product_uuid"
  ];
  environment.systemPackages = [ pkgs.curl ];
  programs.bash.loginShellInit = ''
    . /etc/profile.d/ghostrack-network.sh
  '';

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

  nix.settings = {
    experimental-features = [
      "nix-command"
      "flakes"
    ];
    # Nix collects garbage while it builds or copies into the store once free
    # space falls below min-free, until max-free is free.
    min-free = lib.mkDefault (128 * 1024 * 1024);
    max-free = lib.mkDefault (512 * 1024 * 1024);
  };
}
