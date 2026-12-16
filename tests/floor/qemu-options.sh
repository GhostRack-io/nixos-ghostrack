# Shared QEMU arguments for the image refresh guests.

refresh_qemu_options() { # NAME CPU CORES MEMORY_MIB [SSH_PORT] [RESTRICT] [MACHINE]
    local net=user,id=net0
    [[ -z ${5:-} ]] || net+=",hostfwd=tcp:127.0.0.1:$5-10.0.2.15:22"
    [[ -z ${6:-} ]] || net+=",restrict=on"
    # shellcheck disable=SC2034 # consumed by the sourcing script
    qemu_options=(-name "$1" -machine "${7:-q35},accel=kvm" -cpu "$2" -smp "$3" -m "$4"
                  -nodefaults -no-user-config -vga std -display none -monitor none
                  -netdev "$net")
}
