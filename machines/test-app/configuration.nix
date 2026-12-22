{ config, pkgs, ... }:
let
  stateDirectory = "nix-test-app";
  webRoot = "/run/${stateDirectory}";
  cacheControl = "add_header Cache-Control no-store always;";
in
{
  system.stateVersion = "26.11";

  networking.firewall.allowedTCPPorts = [ 80 ];

  services.nginx = {
    enable = true;
    virtualHosts."_" = {
      default = true;
      root = webRoot;
      locations = {
        "= /" = {
          extraConfig = ''
            ${cacheControl}
            default_type text/html;
            try_files /index.html =404;
          '';
        };
        "= /nix.json".extraConfig = ''
          ${cacheControl}
          default_type application/json;
          try_files /nix.json =404;
        '';
        "/".return = "404";
      };
    };
  };

  systemd.services.nginx = {
    wants = [ "nix-test-app-render.service" ];
    after = [ "nix-test-app-render.service" ];
    # DynamicUser puts persistent state under a root-only parent. Expose
    # only the app's output directory in nginx's mount namespace.
    serviceConfig.BindReadOnlyPaths = [
      "/var/lib/private/${stateDirectory}:${webRoot}"
    ];
  };

  systemd.services.nix-test-app-render = {
    description = "Render the GhostRack NixOS test app";
    wantedBy = [ "multi-user.target" ];
    wants = [ "network-online.target" ];
    after = [ "network-online.target" ];
    path = [
      config.nix.package
      pkgs.coreutils
      pkgs.iproute2
      pkgs.systemd
    ];
    environment.NIX_REMOTE = "daemon";
    serviceConfig = {
      Type = "oneshot";
      ExecStart = "${pkgs.python3Minimal}/bin/python3 -I ${./render.py}";
      DynamicUser = true;
      StateDirectory = stateDirectory;
      StateDirectoryMode = "0755";
      ProtectSystem = "strict";
      ProtectHome = true;
      PrivateTmp = true;
      NoNewPrivileges = true;
      TimeoutStartSec = "60s";
    };
  };

  systemd.timers.nix-test-app-render = {
    description = "Refresh the GhostRack NixOS test app";
    wantedBy = [ "timers.target" ];
    timerConfig = {
      OnUnitActiveSec = "1min";
      AccuracySec = "5s";
    };
  };
}
