{ pkgs, ... }:
{
  system.stateVersion = "26.11";

  systemd.services.hello = {
    description = "Example service";
    wantedBy = [ "multi-user.target" ];
    serviceConfig = {
      Type = "oneshot";
      RemainAfterExit = true;
      ExecStart = "${pkgs.coreutils}/bin/echo Hello from GhostRack";
    };
  };
}
