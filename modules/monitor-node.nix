# Runs an alerting script the operator installs, every minute. Nothing runs
# until the operator has put the script, its configuration (which holds the
# alert topic and token) and an `enabled` flag file under the directory below,
# so a configuration with this module and no install starts nothing and fails
# nothing.
{ config, lib, pkgs, ... }:
let
  cfg = config.services.ghostrack-monitor-node;
  directory = "/var/lib/ghostrack-monitor";
in
{
  options.services.ghostrack-monitor-node.enable = lib.mkEnableOption "the operator's alerting script, run every minute once installed";

  config = lib.mkIf cfg.enable {
    systemd.services.ghostrack-monitor = {
      description = "Alerting script: check this machine and push alerts";
      after = [ "network-online.target" ];
      wants = [ "network-online.target" ];
      # The programs the script runs.
      path = with pkgs; [
        bash
        coreutils
        curl
        findutils
        gawk
        gnugrep
        gnused
        jq
        systemd
        util-linux
      ];
      environment = {
        GHOSTRACK_MONITOR_CONFIG = "${directory}/monitor.conf";
        # The run's scratch is memory, not the disk.
        TMPDIR = "/run/ghostrack-monitor";
      };
      unitConfig.ConditionPathExists = [
        "${directory}/ghostrack-monitor"
        "${directory}/monitor.conf"
        "${directory}/enabled"
      ];
      # A oneshot is never restarted by a switch.
      restartIfChanged = false;
      serviceConfig = {
        Type = "oneshot";
        ExecStart = "${pkgs.bash}/bin/bash ${directory}/ghostrack-monitor run";
        # Within the minute of its timer.
        TimeoutStartSec = "50s";
        StateDirectory = "gigahost-monitor";
        StateDirectoryMode = "0700";
        # A silence lives here and outlasts a run.
        RuntimeDirectory = "ghostrack-monitor";
        RuntimeDirectoryMode = "0700";
        RuntimeDirectoryPreserve = "yes";
        ProtectSystem = "strict";
        ReadWritePaths = [
          "/var/lib/gigahost-monitor"
          "/run/ghostrack-monitor"
        ];
        PrivateTmp = true;
        NoNewPrivileges = true;
        ProtectHome = "read-only";
        Nice = 5;
      };
    };

    systemd.timers.ghostrack-monitor = {
      description = "Alerting script: every minute";
      wantedBy = [ "timers.target" ];
      timerConfig = {
        OnCalendar = "minutely";
        AccuracySec = "5s";
      };
    };
  };
}
