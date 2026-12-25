#!/bin/sh
# Read-only inventory. Safe to run on a newly installed guest without Python.
set -u
printf '%s\n' 'UTM guest tools 0.2.0 / FreeBSD inventory'
uname -srm
if command -v freebsd-version >/dev/null 2>&1; then
    freebsd-version -kru
fi
printf 'UID %s\n' "$(id -u)"
if command -v kldstat >/dev/null 2>&1; then
    kldstat -v 2>/dev/null | grep -Ei 'virtio_(console|gpu|p9fs)|vtcon|virtio_pci' || :
fi
for port in com.redhat.spice.0 org.spice-space.webdav.0 org.qemu.guest_agent.0; do
    path="/dev/vtcon/$port"
    if [ -c "$path" ]; then
        ls -lL "$path"
        if [ -r "$path" ] && [ -w "$path" ]; then
            printf '%s\n' "  read/write permitted for current user"
        else
            printf '%s\n' "  check device permissions"
        fi
    else
        printf '%s\n' "$path unavailable"
    fi
done
if command -v python3 >/dev/null 2>&1; then
    python3 --version
else
    printf '%s\n' 'Install Python 3.10+ as root with pkg install python3'
fi
if ! command -v xclip >/dev/null 2>&1; then
    printf '%s\n' 'X11 requires xclip. Install as root with pkg install xclip'
fi
printf '%s\n' 'No channel opened or system settings changed.'
