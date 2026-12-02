{
  config,
  lib,
  pkgs,
  ...
}:
let
  cfg = config.services.ghostrack-deploy;
  origin = lib.types.strMatching "https://[a-z0-9.\\-]+(:[0-9]+)?";
  agent = pkgs.writeShellApplication {
    name = "ghostrack-deploy-agent";
    runtimeInputs = [
      config.nix.package
      pkgs.coreutils
      pkgs.curl
      pkgs.gnugrep
      pkgs.jq
      pkgs.socat
      pkgs.systemd
      pkgs.util-linux
      pkgs.xxd
    ];
    text = builtins.readFile ./deploy-agent.sh;
  };
in
{
  options.services.ghostrack-deploy = {
    enable = lib.mkEnableOption "the GhostRack NixOS deployment agent";
    coreOrigin = lib.mkOption {
      type = origin;
      default = "https://api.ghostrack.io";
      description = "Trusted GhostRack core HTTPS origin for guest identity.";
    };
    appOrigin = lib.mkOption {
      type = origin;
      default = "https://api.ghostrack.io";
      description = "Trusted GhostRack app HTTPS origin for guest deployments.";
    };
    # Earlier releases required this. The agent now takes the cache URL from
    # the authenticated offer, bound to the token's account.
    cacheOrigin = lib.mkOption {
      type = lib.types.nullOr origin;
      default = null;
      visible = false;
      description = "Deprecated and ignored.";
    };
  };

  config = lib.mkIf cfg.enable {
    warnings = lib.optional (cfg.cacheOrigin != null) "ghostrack-deploy: cacheOrigin is ignored";
    systemd.services.ghostrack-deploy = {
      description = "Apply GhostRack NixOS deployments";
      wantedBy = [ "multi-user.target" ];
      after = [
        "ghostrack-register-store.service"
        "network-online.target"
        "nix-daemon.socket"
      ];
      # Wants, not Requires: a switch that restarts the socket must not stop
      # the agent that runs the switch.
      wants = [
        "network-online.target"
        "nix-daemon.socket"
      ];
      # The agent runs the switch itself. Restarting it during `switch`
      # would kill the deployment that is applying the new system.
      restartIfChanged = false;
      stopIfChanged = false;
      environment = {
        GHOSTRACK_CORE_ORIGIN = cfg.coreOrigin;
        GHOSTRACK_APP_ORIGIN = cfg.appOrigin;
        GHOSTRACK_PUBLIC_CACHE_KEYS = lib.concatStringsSep " " config.nix.settings.trusted-public-keys;
      };
      serviceConfig = {
        ExecStart = lib.getExe agent;
        RuntimeDirectory = "ghostrack-deploy";
        RuntimeDirectoryMode = "0700";
        StateDirectory = "ghostrack-deploy";
        StateDirectoryMode = "0700";
        UMask = "0077";
        Restart = "always";
        RestartSec = "5s";
      };
    };
  };
}
