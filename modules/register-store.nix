# Registers the stock image's Nix store on its first boot. Part of every
# GhostRack system, not only the image: a deploy that switches a stock
# container to an app system must find this unit unchanged. Removed, the
# switch stops it, and its requiredBy stops sshd and nix-daemon.socket with
# it, and the deploy agent that runs the switch (2026-12-01).
{ config, lib, ... }:
{
  systemd.services.ghostrack-register-store = {
    description = "Register the image's Nix store";
    unitConfig = {
      DefaultDependencies = false;
      ConditionPathExists = "/nix-path-registration";
    };
    wantedBy = [ "sysinit.target" ];
    requiredBy = [
      "sshd.service"
      "nix-daemon.service"
      "nix-daemon.socket"
    ];
    before = [
      "sysinit.target"
      "shutdown.target"
      "sshd.service"
      "nix-daemon.service"
      "nix-daemon.socket"
    ];
    after = [ "local-fs.target" ];
    conflicts = [ "shutdown.target" ];
    restartIfChanged = false;
    serviceConfig = {
      Type = "oneshot";
      RemainAfterExit = true;
    };
    script = ''
      set -eu
      nix_store=${lib.getExe' config.nix.package.out "nix-store"}
      nix_env=${lib.getExe' config.nix.package.out "nix-env"}
      profile=/nix/var/nix/profiles/system

      "$nix_store" --load-db < /nix-path-registration
      if ! active=$(readlink -e "$profile") || ! "$nix_store" --query --hash "$active" >/dev/null; then
        "$nix_env" --profile "$profile" --set /run/current-system
      fi
      rm /nix-path-registration
    '';
  };
}
