#!/bin/sh
# Applies t3os to an Ubuntu 26.04 machine that is already running, and keeps
# its disk, its files and its network settings. The installer in the stick
# makes a new Ubuntu on an empty disk (or over an ERASE); this is the way to
# keep an existing server or virtual machine (docs/vps.md).
#
# Run it as root on the machine, with the t3os folder that build.sh made
# (stick/.cache/stage/t3os on your computer, or /cdrom/t3os on the stick):
#
#   sudo sh t3os/apply.sh
#
# It prints every change. It does not touch disks, partitions, LVM or netplan.
# Reboot when it ends: the first boot runs on the next start and installs the
# tools, T3 Code and the agent screen, as on a new install.
set -eu
src=$(cd "$(dirname "$0")" && pwd)
t=/

die() { echo "t3os apply: $*" >&2; exit 1; }
say() { echo "t3os apply: $*"; }

[ "$(id -u)" = 0 ] || die "run it as root: sudo sh $0"
[ -r "$src/settings" ] || die "there is no settings file in $src. Run this from the t3os folder that build.sh staged."
. "$src/settings"
user=${T3OS_USER:?settings has no T3OS_USER}

# t3os is built for Ubuntu 26.04: other releases have other packages and kernels.
[ -r "$t/etc/os-release" ] || die "cannot read $t/etc/os-release: this is not Ubuntu. Nothing was changed."
os=$(. "$t/etc/os-release"; echo "${ID:-} ${VERSION_ID:-}")
[ "$os" = "ubuntu 26.04" ] || die "t3os in place needs Ubuntu 26.04, and this is: ${os#* } ($os). Nothing was changed."
[ "$(uname -m)" = x86_64 ] || die "t3os needs a 64-bit Intel or AMD machine. Nothing was changed."
id "$user" >/dev/null 2>&1 || die "there is no user '$user' on this machine. Set T3OS_USER to its login name, build again, and copy the new folder. Nothing was changed."
[ ! -e "$t/etc/t3os/build-id" ] || die "t3os is already applied here. To run it again, remove /etc/t3os/build-id and /var/lib/t3os/done first."

say "keeping the disk, its partitions, its files and its network settings"
group=$(id -gn "$user")
home=$(getent passwd "$user" 2>/dev/null | cut -d: -f6 || true)
[ -n "$home" ] || home=/home/$user

# The same files, settings and services that stick/late.sh installs on a new system.
cp -R "$src/root/." "$t/"
install -D -m 644 "$src/settings" "$t/etc/t3os/settings"
# Agents are root on their own box.
install -d -m 750 "$t/etc/sudoers.d"
echo "$user ALL=(ALL) NOPASSWD:ALL" >"$t/etc/sudoers.d/90-t3os"
chmod 440 "$t/etc/sudoers.d/90-t3os"
chmod 755 "$t/usr/local/sbin/t3os-firstboot" "$t/usr/local/sbin/net-watchdog" "$t/usr/local/sbin/t3os-wifi" \
  "$t/usr/local/sbin/t3os-tailscale-join" "$t/usr/local/sbin/t3os-kernel-check" "$t/usr/local/sbin/t3os-desktop-setup" "$t/usr/local/bin/t3os-space" \
  "$t/etc/networkd-dispatcher/routable.d/50-t3os-wifi-powersave" "$t/etc/update-motd.d/01-t3os" "$t/usr/local/lib/t3os/release" \
  "$t/usr/local/lib/t3os/console" "$t/usr/local/lib/t3os/panel" "$t/usr/local/bin/google-chrome"
install -D -m 644 "$src/build-id" "$t/etc/t3os/build-id"
install -D -m 644 "$src/history.jsonl" "$t/var/lib/t3os/history.jsonl"
if [ -s "$src/tailscale-authkey" ]; then
  install -D -m 600 "$src/tailscale-authkey" "$t/etc/t3os/tailscale-authkey"
  install -D -m 644 "$src/tailscale-tags" "$t/etc/t3os/tailscale-tags"
fi

# The keys from the build are added to the ones that can already log in. None is removed.
[ -d "$t$home" ] || install -d -m 755 "$t$home"
install -d -m 700 "$t$home/.ssh"
chown "$user:$group" "$t$home/.ssh"
if [ ! -f "$t$home/.ssh/authorized_keys" ]; then : >"$t$home/.ssh/authorized_keys"; fi
while IFS= read -r key; do
  [ -z "$key" ] || grep -Fxq "$key" "$t$home/.ssh/authorized_keys" || printf '%s\n' "$key" >>"$t$home/.ssh/authorized_keys"
done <"$src/authorized_keys"
chmod 600 "$t$home/.ssh/authorized_keys"
chown "$user:$group" "$t$home/.ssh/authorized_keys"

# The machine keeps its own SSH host key: it is what your known_hosts and the
# provider's console expect. The build's key is used only when there is none.
if [ ! -s "$t/etc/ssh/ssh_host_ed25519_key" ]; then
  install -D -m 600 "$src/ssh_host_ed25519_key" "$t/etc/ssh/ssh_host_ed25519_key"
  install -D -m 644 "$src/ssh_host_ed25519_key.pub" "$t/etc/ssh/ssh_host_ed25519_key.pub"
fi

# Keep the machine's name when the build did not choose one.
if [ -z "${T3OS_HOSTNAME:-}" ] && [ -s "$t/etc/hostname" ]; then
  name=$(tr -d '[:space:]' <"$t/etc/hostname")
  if printf '%s\n' "$name" | grep -Eq '^[a-z0-9]([a-z0-9-]{0,40}[a-z0-9])?$'; then
    sed -i "s/^T3OS_HOSTNAME=.*/T3OS_HOSTNAME=$name/" "$t/etc/t3os/settings"
  fi
fi
# Keep the console password: on a server it may be the only way in at the
# provider's screen. t3os-firstboot locks it when T3OS_LOCK_PASSWORD is not 0.
sed -i 's/^T3OS_LOCK_PASSWORD=.*/T3OS_LOCK_PASSWORD=0/' "$t/etc/t3os/settings"

sed -i 's/ *console=tty9//g' "$t/etc/default/grub" "$t"/etc/default/grub.d/*.cfg 2>/dev/null || true
# The network stays as it is: the provider's netplan or cloud-init keeps the
# address. The stick's network.yaml is for the installer only.
if [ -s "$src/wifi.yaml" ]; then
  install -D -m 600 "$src/wifi.yaml" "$t/etc/t3os/wifi.yaml"
fi

# No LVM volumes are made, so the existing swap, /home and data stay where they
# are. The stamp makes first boot skip its storage step.
touch "$t/var/lib/t3os/storage.done"

systemctl daemon-reload
systemctl enable t3os-firstboot.service t3os-wifi.service hw-watchdog-load.service \
  net-watchdog.timer chrony-wait.service cpu-performance.service t3os-kernel-check.service t3os-firewall.service
systemctl mask sleep.target suspend.target hibernate.target hybrid-sleep.target suspend-then-hibernate.target
# /tmp on disk. The 26.04 default is a RAM tmpfs that agents fill.
systemctl mask tmp.mount
"$t/usr/local/lib/t3os/console" "first boot pending"

say "the firewall lets in only SSH (22) and Tailscale (41641) from the internet after the reboot"
say "open more ports in /etc/t3os/firewall.nft first, or run: systemctl disable t3os-firewall"
say "t3os is applied and nothing was erased. Reboot to finish: sudo reboot"
say "the first boot takes 10 to 30 minutes and installs the tools, T3 Code and the agent screen"
