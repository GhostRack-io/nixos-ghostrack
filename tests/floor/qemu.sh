#!/usr/bin/env bash
set -euo pipefail
root=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)
# shellcheck source=tests/floor/qemu-options.sh
. "$root/qemu-options.sh"

mode=$1 work=$2 runtime=$3 port=${4:-}
case $mode in
    builder)
        refresh_qemu_options kept-image-builder host 4 6144 "$port"
        ovmf_code=
        for candidate in /usr/share/OVMF/OVMF_CODE_4M.fd /usr/share/OVMF/OVMF_CODE.fd; do
            if [[ -r $candidate && -r ${candidate/CODE/VARS} ]]; then
                ovmf_code=$candidate
                break
            fi
        done
        [[ -n $ovmf_code ]]
        cp -- "${ovmf_code/CODE/VARS}" "$work/vars.fd"
        exec qemu-system-x86_64 "${qemu_options[@]}" -no-reboot \
            -serial stdio -qmp "unix:$runtime/builder.qmp,server=on,wait=off" \
            -drive "if=pflash,format=raw,unit=0,readonly=on,file=$ovmf_code" \
            -drive "if=pflash,format=raw,unit=1,file=$work/vars.fd" \
            -drive "file=$work/builder.qcow2,if=none,id=root,format=qcow2,discard=unmap,detect-zeroes=unmap" \
            -device virtio-blk-pci,drive=root,bootindex=1 \
            -drive "file=$runtime/seed.img,if=none,id=seed,format=raw,readonly=on" \
            -device virtio-blk-pci,drive=seed \
            -device virtio-net-pci,netdev=net0 -device virtio-rng-pci
        ;;
    unpack|floor)
        # QEMU's generic 64-bit CPU omits the v2 features, as a level-1
        # image must be able to run without them.
        args=()
        discard=
        if [[ $mode == unpack ]]; then
            refresh_qemu_options kept-image-unpack qemu64 1 512 '' restricted pc
            # shellcheck disable=SC2054 # QEMU options take commas
            args=(-drive "file=$work/layers.img,format=raw,if=none,id=layers,readonly=on"
                  -device virtio-blk-pci,drive=layers)
        else
            refresh_qemu_options kept-image-floor qemu64 1 256 "$port" restricted pc
            discard=,discard=unmap
        fi
        exec qemu-system-x86_64 "${qemu_options[@]}" -no-reboot \
            -kernel "$work/kernel/bzImage" -initrd "$work/kernel/initramfs.cpio.zst" \
            -append 'console=ttyS0 quiet panic=-1 gh.v=3 gh.hostname=kept-image-floor gh.ip4=10.0.2.15/24 gh.gw4=10.0.2.2 gh.dns=10.0.2.3 gh.vsock=10115' \
            -serial stdio -qmp "unix:$runtime/$mode.qmp,server=on,wait=off" \
            -drive "file=$work/root.img,format=raw,if=none,id=root$discard" -device virtio-blk-pci,drive=root \
            "${args[@]}" \
            -device virtio-net-pci,netdev=net0 -device virtio-rng-pci \
            -fw_cfg "name=opt/gigahost/config,file=$runtime/$mode.json" \
            -fw_cfg "name=opt/ghostrack/config,file=$runtime/$mode.json"
        ;;
    *) exit 2 ;;
esac
