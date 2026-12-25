#!/bin/sh
# From the FreeBSD clone: sh guest-tools/setup.sh
set -eu
[ "$(uname -s)" = FreeBSD ] && [ "$(id -u)" -ne 0 ] || {
    echo 'Spusť v účtu uživatele X11 na FreeBSD.' >&2
    exit 1
}
PATH=/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin
export PATH
DISPLAY=${DISPLAY:-:0}
export DISPLAY
cd "$(dirname "$0")"
port=/dev/vtcon/com.redhat.spice.0
if [ ! -c "$port" ]; then
    echo "Chybí $port. Zkontroluj virtio_console a Clipboard Sharing v UTM." >&2
    exit 1
fi
missing=
[ -x /usr/local/bin/python3 ] || missing="$missing python3"
[ -x /usr/local/bin/xclip ] || missing="$missing xclip"
if [ -n "$missing" ]; then
    echo "Pro instalaci balíčků$missing si su vyžádá heslo roota ve VM."
    /usr/bin/su -l root -c "/usr/sbin/pkg install -y$missing"
fi
python3 -c 'import sys; sys.exit(0 if sys.version_info >= (3,10) else "Potřebuji Python 3.10+.")'
./utm-guest doctor
./utm-guest start --open-as-root
echo 'Agent běží na pozadí. Vypneš ho z kořene klonu příkazem ./guest-tools/utm-guest stop'
