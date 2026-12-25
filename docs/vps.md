# Servers and virtual machines (VPS)

t3os was made for a spare PC on a desk: a USB stick, DHCP on the local network, one
internal disk. This fork adds what a rented server or a virtual machine needs:

- **Static Ethernet**, so a machine on a fixed address gets online at its first start.
- **A disk to choose, and permission to erase it**, for a machine that has no keyboard
  and screen to pick ERASE in the boot menu.
- **In-place apply** (`stick/apply.sh`): t3os on an Ubuntu 26.04 machine that is already
  running, keeping its disk, its files, its network settings and its name. Nothing is
  erased. This is the way when the data must stay.

The rest is the same as on a PC: the first boot installs the tools, Claude Code, Codex,
T3 Code and the agent screen. `docs/setup-by-hand.md` has the steps around it.

## What a server needs

- A 64-bit Intel or AMD processor. ARM still does not work.
- 8 GB of RAM, and a disk of 30 GB or more. 128 GB or more is better.
- To boot the t3os ISO as a virtual CD (most providers that offer custom ISOs or a
  rescue console with an upload do), or an existing Ubuntu 26.04 for the in-place way.
- `T3OS_PASSWORD_HASH` when the provider's console is the only way in before SSH works.

## Settings

All of them go in `~/.config/t3os/build.env` or in the environment of `stick/build.sh`,
like the other settings at the top of [build.sh](../stick/build.sh).

| Setting | What it does |
|---|---|
| `T3OS_NET_IPV4` | Static IPv4 address with prefix, for example `203.0.113.10/24`. Without any `T3OS_NET_*` setting, Ethernet uses DHCP as before. |
| `T3OS_NET_GATEWAY` | IPv4 default gateway. Required with `T3OS_NET_IPV4`. A gateway outside the subnet (a `/32` address) gets `on-link: true`. |
| `T3OS_NET_DNS` | DNS servers, separated by commas or spaces. Default: `1.1.1.1,9.9.9.9`. |
| `T3OS_NET_IPV6`, `T3OS_NET_GATEWAY6` | The same for a static IPv6 address. Both are needed together. |
| `T3OS_NET_IFACE` | The interface name or pattern for the static address, for example `eth0` or `ens3`. Default: `en*` and `eth*`, the same two that the DHCP config covers. |
| `T3OS_DISK` | The disk to install on, for example `/dev/vda`. Without it the installer takes the largest internal disk, as on a PC. |
| `T3OS_ERASE` | `1`: the install may erase the disk that has data, without a keypress in the boot menu. With more than one disk, set `T3OS_DISK` too. |
| `T3OS_PASSWORD_HASH` | Console login, as a SHA-512 crypt hash: `openssl passwd -6`. Without it the console is locked, and SSH keys only work once the network is up. |
| `T3OS_HOSTNAME`, `T3OS_USER` | The name of the machine and the login. On a VPS, use the user that the provider's image has, for example `ubuntu`. |
| `T3OS_INSTALL_PING=0` | No anonymous "install completed" ping ([Security](security.md#what-t3os-sends)). |

`stick/build.sh` checks these before the big downloads. `T3OS_DISK` and `T3OS_ERASE`
reach the installer through the stick's `settings`. The static settings become
`/etc/netplan/60-t3os.yaml` on the new system; without them `late.sh` writes the DHCP
config for `en*` and `eth*` as before.

### Example `build.env` for a server

Get this fork and build from the checkout (it builds from a git clone):

```sh
git clone https://github.com/cleardev666/t3os ~/t3os
```

```sh
SSH_KEYS_FILE=~/.ssh/id_ed25519.pub
T3OS_USER=ubuntu
T3OS_HOSTNAME=vps-1
T3OS_PASSWORD_HASH=$6$rounds=...          # openssl passwd -6
T3OS_NET_IPV4=203.0.113.10/24
T3OS_NET_GATEWAY=203.0.113.1
T3OS_NET_DNS=1.1.1.1,9.9.9.9
T3OS_DISK=/dev/vda
T3OS_ERASE=1
T3OS_INSTALL_PING=0
```

Then `T3OS_CONFIG=~/.config/t3os/build.env stick/build.sh`, and boot the ISO as the
machine's virtual CD. A server that hands out addresses by DHCP needs none of the
`T3OS_NET_*` settings. A provider that only accepts qcow2 or raw images has no path yet
other than the in-place way below.

## Wipe install or in place

**Wipe install.** The ISO installer makes a new Ubuntu 26.04 on the disk and erases what
was there. It needs a disk of its own: a fresh server, or one whose data you have copied
off first. `T3OS_DISK` picks the disk, so other disks can stay; `T3OS_ERASE=1` lets the
default boot entry install over a disk that has data. After the first restart the box
behaves like any t3os PC: it joins Tailscale if the stick had a key, installs the tools
and the agent screen, and the console login uses `T3OS_PASSWORD_HASH`.

**In place, keeping the data.** `stick/apply.sh` applies t3os to an Ubuntu 26.04 machine
that is already running, with the staged folder that `build.sh` leaves in
`stick/.cache/stage/t3os` (it is also on the ISO, at `/cdrom/t3os`):

```sh
rsync -a stick/.cache/stage/t3os/ root@203.0.113.10:/root/t3os/
ssh -t root@203.0.113.10 'sh /root/t3os/apply.sh'
ssh -t root@203.0.113.10 'reboot'
```

What it changes:

- The t3os files, the same ones `late.sh` installs: settings, the `t3os` command, the
  doctor, the agent shell, the systemd units and the first-boot service.
- Passwordless `sudo` for `T3OS_USER`, from `/etc/sudoers.d/90-t3os`.
- The SSH keys from the build are **added** to `~/.ssh/authorized_keys` of `T3OS_USER`;
  none is removed. Password login over SSH is off, as on any t3os box
  (`/etc/ssh/sshd_config.d/00-t3os.conf`).
- On the next start, `t3os-firstboot` runs as on a new install: packages, tools, Claude
  Code, Codex, T3 Code and the agent screen, 10 to 30 minutes. The `storage` step is
  skipped; no LVM volumes are made. Like a new install, it purges `snapd` and
  `kdump-tools` and runs `apt full-upgrade`.

What it keeps:

- The disk, its partitions, its swap and every file on it.
- The network: the provider's netplan or cloud-init config is not touched, and
  `T3OS_NET_*` is not used here. The kernel from `t3os-kernel.sources` is installed by the
  first boot.
- The machine's host name, when `T3OS_HOSTNAME` was not set at build time.
- The machine's console password: `apply.sh` sets `T3OS_LOCK_PASSWORD=0`, so the password
  at the provider's console keeps working.
- The machine's own SSH host key. The build's key is installed only when there is none,
  so `known_hosts` and the provider's console do not see a new machine.
- The existing user and home folder. `T3OS_USER` has to be a user that exists.

`apply.sh` refuses to start when the machine is not Ubuntu 26.04 on x86-64, when
`T3OS_USER` does not exist, or when t3os was already applied (an existing
`/etc/t3os/build-id`). It changes nothing before it checks these.

## Before you reboot

- **The firewall.** `t3os-firewall.service` is enabled by the install and by `apply.sh`.
  From the internet it lets in only SSH (22) and Tailscale (41641). A server that serves
  web pages or other ports adds them to `/etc/t3os/firewall.nft` first and reloads with
  `sudo systemctl reload t3os-firewall`; or turns the firewall off for now with
  `sudo systemctl disable --now t3os-firewall`. [Security](security.md#the-firewall) has
  the details.
- **The first start downloads the newest tools** and needs the internet. `T3OS_NET_*` is
  what gets a static server online.
- **Tailscale** is the easiest way in and out; `T3OS_HOSTNAME` is the name it joins with.
  `t3 connect --for you@example.com`, `t3 pair --tailscale` and the other ways in
  (`docs/setup-by-hand.md`, step 7) work as on a PC.

## Limits

- ARM processors do not work yet: the Ubuntu ISO, the package layer and `layer.sh` are
  amd64.
- There is no qcow2 or raw image output. A provider that cannot boot a custom ISO needs
  the in-place way, or an image made by running the ISO in a local VM.
- In-place apply needs Ubuntu 26.04 and skips t3os's LVM layout: the existing swap and
  `/home` stay as they are, and there is no separate `/var/lib/t3` volume.
- The in-place steps and the static netplan are covered by the unit tests
  (`tests/test_vps.py`). The full installer test `tests/vm-install.sh` and a real
  provider were not run for this fork yet.
- The fork does not publish releases yet. Build from a clone (`stick/build.sh` does),
  and note that `t3os update` and the doctor still look at upstream's releases: set
  `T3OS_RELEASES_URL` to the fork once it cuts its own.

This fork lives at <https://github.com/cleardev666/t3os>; the upstream project is
<https://github.com/pingdotgg/t3os>.
