#!/bin/bash
# Make container 9806 heliostat-arch on proxmini from the Arch template and set it up as a Heliostat host with the
# newest release of every component. Run from the repo's top folder in Git Bash on the Windows PC:
#   trial/deploy/arch/rebuild.sh              # make 9806 (stops if it already exists)
#   FORCE=1 trial/deploy/arch/rebuild.sh      # destroy the existing 9806 first, then make it again
# Takes about 25 minutes, most of it building Python. Touches nothing on proxmini but container $CT.
# Afterwards: the desktop and the sender (unit heliostat, port 8082 on 127.0.0.1, plain HTTP) run as user dev; the
# test password is in ~dev/.config/heliostat-arch/test-password on the container (never print it).
set -euo pipefail

CT=${CT:-9806}
NAME=${NAME:-heliostat-arch}
TEMPLATE=${TEMPLATE:-local:vztmpl/archlinux-base_20260420-1_amd64.tar.zst}
SSHCFG=${SSHCFG:-C:/Hyper-V/heliostat-dev/ssh_config}
KEY=${KEY:-$HOME/.ssh/heliostat_dev.pub}
PVE=${PVE:-proxmini}
pct() { ssh "$PVE" pct "$@"; }

if ssh "$PVE" "pct status $CT" >/dev/null 2>&1; then
    [ "${FORCE:-}" = 1 ] || { echo "container $CT exists; FORCE=1 destroys it and makes it again" >&2; exit 1; }
    [ "$(ssh "$PVE" "pct config $CT" | awk '/^hostname:/{print $2}')" = "$NAME" ] ||
        { echo "container $CT is not $NAME; not touching it" >&2; exit 1; }
    pct stop "$CT" 2>/dev/null || true
    pct destroy "$CT" --purge
fi

echo "=== create $CT"
pct create "$CT" "$TEMPLATE" --hostname "$NAME" --ostype archlinux --unprivileged 1 --features nesting=1 \
    --cores 8 --memory 4096 --swap 1024 --rootfs local-zfs:24 --net0 name=eth0,bridge=vmbr0,ip=dhcp \
    --onboot 0 --tags heliostat \
    --description "'Heliostat test host: Arch Linux with the newest release of every component (trial/deploy/arch/). Safe to delete.'"
pct start "$CT"
sleep 5
# The GPU's render device, owned inside the container by its own render group (Arch's id differs from Debian's 992)
gid=$(ssh "$PVE" "pct exec $CT -- getent group render" | cut -d: -f3)
pct set "$CT" --dev0 "/dev/dri/renderD128,gid=$gid"
pct reboot "$CT"
sleep 5

echo "=== ssh"
ssh "$PVE" "pct exec $CT -- sh -c 'mkdir -p -m 700 /root/.ssh && cat > /root/.ssh/authorized_keys && chmod 600 /root/.ssh/authorized_keys'" < "$KEY"
# pacman cannot download in its sandbox in an unprivileged container (setup.sh explains). A full upgrade with
# openssh: the template is months old, and installing one package without upgrading the rest fails on dependencies.
ssh "$PVE" "pct exec $CT -- sh -c 'sed -i s/^#DisableSandbox/DisableSandbox/ /etc/pacman.conf && pacman-key --init >/dev/null 2>&1 && pacman-key --populate archlinux >/dev/null 2>&1 && pacman -Syu --noconfirm --needed openssh >/dev/null && systemctl enable --now sshd'"
ip=""
for i in $(seq 30); do
    ip=$(ssh "$PVE" "pct exec $CT -- ip -4 -o addr show eth0" | awk '{print $4}' | cut -d/ -f1) && [ -n "$ip" ] && break
    sleep 2
done
[ -n "$ip" ] || { echo "no address on eth0" >&2; exit 1; }
if grep -q "^Host $NAME\$" "$SSHCFG"; then
    # the address comes from DHCP and may have changed: rewrite the HostName under this Host entry
    sed -i "/^Host $NAME\$/,/^Host /s/^  HostName .*/  HostName $ip/" "$SSHCFG"
else
    printf '\nHost %s\n  HostName %s\n  HostKeyAlias %s\n  User root\n  IdentityFile ~/.ssh/heliostat_dev\n  IdentitiesOnly yes\n  StrictHostKeyChecking accept-new\n  UserKnownHostsFile C:/Hyper-V/heliostat-dev/known_hosts\n  ServerAliveInterval 30\n' \
        "$NAME" "$ip" "$NAME" >> "$SSHCFG"
fi
# a remade container has new host keys
ssh-keygen -f "$(dirname "$SSHCFG")/known_hosts" -R "$NAME" >/dev/null 2>&1 || true
echo "$NAME is $ip"

echo "=== setup"
"$(dirname "$0")/push.sh" "$NAME"
ssh -F "$SSHCFG" "$NAME" 'systemd-run --wait --pipe --collect --unit=heliostat-setup /opt/heliostat-repo/trial/deploy/arch/setup.sh'
ssh -F "$SSHCFG" "$NAME" 'su - dev -c "XDG_RUNTIME_DIR=/run/user/1000 systemctl --user enable --now heliostat; sleep 5; XDG_RUNTIME_DIR=/run/user/1000 systemctl --user is-active hyprland-headless heliostat"'
echo "=== done: forward the sender with  ssh -F $SSHCFG -N -L 127.0.0.1:8092:127.0.0.1:8082 $NAME  and open http://localhost:8092/"
