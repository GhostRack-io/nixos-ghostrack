# What the alerting script's unit must keep, checked when a configuration
# that enables it is evaluated: `nix flake check --no-build` fails if one of
# these breaks.
{
  lib,
  pkgs,
  config,
}:
let
  service = config.systemd.services.ghostrack-monitor;
  timer = config.systemd.timers.ghostrack-monitor;
  directory = "/var/lib/ghostrack-monitor";
  conditions = lib.toList service.unitConfig.ConditionPathExists;
  paths = map lib.getName service.path;
  # bash is packaged as bash-interactive.
  onPath = name: lib.any (path: path == name || lib.hasPrefix "${name}-" path) paths;

  checks = {
    # Without the script, its configuration and the flag, the unit is skipped.
    "the unit starts only with the script, its configuration and the flag" =
      lib.all (file: lib.elem "${directory}/${file}" conditions) [
        "ghostrack-monitor"
        "monitor.conf"
        "enabled"
      ];

    "the unit reads its configuration from the directory and keeps its scratch in memory" =
      service.environment.GHOSTRACK_MONITOR_CONFIG == "${directory}/monitor.conf"
      && service.environment.TMPDIR == "/run/ghostrack-monitor";

    "the unit is a oneshot of fifty seconds that a switch does not restart" =
      service.serviceConfig.Type == "oneshot"
      && service.serviceConfig.TimeoutStartSec == "50s"
      && !service.restartIfChanged;

    "the unit keeps the state and the run directory" =
      service.serviceConfig.StateDirectory == "gigahost-monitor"
      && service.serviceConfig.RuntimeDirectory == "ghostrack-monitor"
      && service.serviceConfig.RuntimeDirectoryPreserve == "yes"
      && service.serviceConfig.ProtectSystem == "strict";

    # The script's commands: shell, file tools, flock, jq, curl, awk, grep,
    # sed, and systemctl.
    "the unit's path has the programs the script runs" = lib.all onPath [
      "bash"
      "coreutils"
      "util-linux"
      "jq"
      "curl"
      "gawk"
      "gnugrep"
      "gnused"
      "findutils"
      "systemd"
    ];

    "the timer runs every minute" =
      timer.timerConfig.OnCalendar == "minutely"
      && timer.timerConfig.AccuracySec == "5s"
      && lib.elem "timers.target" timer.wantedBy;
  };

  failed = lib.attrNames (lib.filterAttrs (_: ok: !ok) checks);
in
if failed == [ ] then
  pkgs.writeText "monitor-node-checks" (lib.concatLines (lib.attrNames checks))
else
  throw "monitor-node: ${lib.concatStringsSep "; " failed}"
