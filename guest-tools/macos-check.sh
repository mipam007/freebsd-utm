#!/bin/sh
# Run on macOS while utm-guest run --backend x11 is active in the VM.
set -eu
case ${1-} in
    ''|-*|*[!A-Za-z0-9._@%:-]*) set -- ;;
esac
if [ "$#" -ne 1 ]; then
    echo 'Použití: sh macos-check.sh mipam@IP_VM' >&2
    exit 2
fi
for tool in pbcopy pbpaste ssh uuidgen cksum; do
    command -v "$tool" >/dev/null || { echo "Chybí $tool." >&2; exit 1; }
done
id=$(uuidgen)
case $id in ''|*[!A-Fa-f0-9-]*) echo 'Neplatný identifikátor.' >&2; exit 1 ;; esac

echo 'Test nahradí obsah obou schránek krátkým českým textem. Původní obsah neobnoví.'
echo 'Teď přepni do okna FreeBSD v UTM. Během testu nic dalšího nekopíruj.'
sleep 5
guest_ssh() {
    if [ -n "${UTM_SSH_CONTROL-}" ]; then
        ssh -S "$UTM_SSH_CONTROL" -a -x -T "$1" 'env DISPLAY=:0 /bin/sh -s'
    else
        ssh -x -T "$1" 'env DISPLAY=:0 /bin/sh -s'
    fi
}
printf 'Mac %s žluťoučký kůň' "$id" | LC_ALL=en_US.UTF-8 pbcopy

# Only the validated nonce and a fixed script go over SSH. Compare checksums
# locally on each side so clipboard contents never enter shell source or logs.
{
    printf 'id=%s\n' "$id"
    cat <<'GUEST'
set -eu
command -v xclip >/dev/null || { echo 'Ve FreeBSD chybí xclip.' >&2; exit 1; }
expected=$(printf 'Mac %s žluťoučký kůň' "$id" | cksum)
tries=10
while [ "$(timeout 2 xclip -selection clipboard -target UTF8_STRING -out </dev/null 2>/dev/null | cksum)" != "$expected" ]; do
    tries=$((tries - 1))
    if [ "$tries" -eq 0 ]; then
        echo 'Mac → FreeBSD selhalo. Zkontroluj agenta a přístup k X11 na :0.' >&2
        exit 1
    fi
    sleep 1
done
echo 'Mac → FreeBSD OK'
# The X11 selection owner runs until the next copy. Detach it from SSH.
printf 'FreeBSD %s česká řeka' "$id" |
    xclip -selection clipboard -target UTF8_STRING -in >/dev/null 2>&1 ||
    { echo 'Zápis do schránky X11 selhal.' >&2; exit 1; }
GUEST
} | guest_ssh "$1"

expected=$(printf 'FreeBSD %s česká řeka' "$id" | cksum)
tries=10
while [ "$(LC_ALL=en_US.UTF-8 pbpaste | cksum)" != "$expected" ]; do
    tries=$((tries - 1))
    if [ "$tries" -eq 0 ]; then
        echo 'FreeBSD → Mac selhalo.' >&2
        exit 1
    fi
    sleep 1
done
echo 'FreeBSD → Mac OK'
