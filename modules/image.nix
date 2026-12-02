{
  config,
  lib,
  modulesPath,
  pkgs,
  ...
}:
{
  imports = [ "${modulesPath}/profiles/minimal.nix" ];

  system.stateVersion = "26.11";
  environment.systemPackages = [
    pkgs.curl
    pkgs.openssh
  ];

  system.build.ghostrackTarball = pkgs.callPackage "${modulesPath}/../lib/make-system-tarball.nix" {
    fileName = "nixos-ghostrack";
    compressCommand = "zstd -T4 -19";
    compressionExtension = ".zst";
    extraInputs = [ pkgs.zstd ];
    storeContents = [
      {
        object = config.system.build.toplevel;
        symlink = "none";
      }
    ];
    contents = [
      {
        source = pkgs.writeText "passwd" "root:x:0:0:System administrator:/root:/run/current-system/sw/bin/bash\n";
        target = "/etc/passwd";
      }
      {
        source = pkgs.writeText "group" "root:x:0:\n";
        target = "/etc/group";
      }
    ];
    # The tarball builder executes extraCommands as a single shell command.
    extraCommands = "${pkgs.bash}/bin/bash ${pkgs.writeText "ghostrack-root.sh" ''
      set -eu
      install -d -m 0755 boot dev proc run sbin sys var
      install -d -m 0700 root
      install -d -m 1777 tmp
      chmod 0644 etc/passwd etc/group
      ln -s ${config.system.build.toplevel}/init sbin/init
    ''}";
  };
}
