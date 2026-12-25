"""Servers and virtual machines: static network, disk choice, and the in-place apply.
Run: python3 -m unittest discover tests"""

import gzip
import hashlib
import os
import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

try:
    import yaml
except ImportError:
    yaml = None

ROOT = Path(__file__).resolve().parents[1]
STICK = ROOT / "stick"

# The same stubs as test_version.py: Ubuntu's package index, curl and xorriso without a network.
DEB = b"deb"
INDEX = "\n".join(f"Package: linux-{kind}-7.3.0-15-generic\nFilename: pool/{kind}.deb\n"
                  f"SHA512: {hashlib.sha512(DEB).hexdigest()}\n" for kind in ("image", "modules")) + \
    "\nPackage: linux-image-generic\nDepends: linux-image-7.3.0-15-generic, linux-modules-7.3.0-15-generic\n"
CURL = """#!/bin/sh
while [ $# -gt 1 ]; do [ "$1" = -o ] && out=$2; shift; done
case $1 in *Packages.gz) cat "$INDEX" ;; *) printf deb >"$out" ;; esac
"""
XORRISO = """#!/bin/sh
while [ $# -gt 1 ]; do [ "$1" = -outdev ] && echo iso >"$2"; shift; done
"""
# GNU-style `sed -i EXPR FILE`, also on macOS.
SED = """#!/bin/sh
if [ "$1" = -i ]; then
    shift
    if [ "$(/usr/bin/uname -s)" = Darwin ]; then exec /usr/bin/sed -i '' -e "$@"; fi
    exec /usr/bin/sed -i -e "$@"
fi
exec /usr/bin/sed "$@"
"""
ID = """#!/bin/sh
if [ "$1" = -u ]; then echo 0; else exec /usr/bin/id "$@"; fi
"""
UNAME = """#!/bin/sh
if [ "$1" = -m ]; then echo "${FAKE_ARCH:-x86_64}"; else exec /usr/bin/uname "$@"; fi
"""
# GNU `install -D`: macOS install has no -D, which makes the folders first.
INSTALL = """#!/usr/bin/env python3
import os, subprocess, sys
args = [a for a in sys.argv[1:] if a != "-D"]
if "-D" in sys.argv[1:] and args:
    os.makedirs(os.path.dirname(os.path.abspath(args[-1])), exist_ok=True)
sys.exit(subprocess.run(["/usr/bin/install", *args]).returncode)
"""


def write_stub(folder, name, text):
    path = folder / name
    path.write_text(text)
    path.chmod(0o755)


class BuildTests(unittest.TestCase):
    """build.sh with simulated downloads. Only the stage is checked, not a real ISO."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name).resolve()
        (self.tmp / "bin").mkdir()
        for name, text in {"curl": CURL, "xorriso": XORRISO}.items():
            (self.tmp / "bin" / name).write_text(text)
            (self.tmp / "bin" / name).chmod(0o755)
        (self.tmp / "index.gz").write_bytes(gzip.compress(INDEX.encode()))
        (self.tmp / "id.pub").write_text("ssh-ed25519 AAAA test\n")
        self.env = {"PATH": f"{self.tmp}/bin:{os.environ['PATH']}", "HOME": os.environ["HOME"], "BASE_ISO": "unused",
                    "INDEX": str(self.tmp / "index.gz"), "T3OS_USER": "tester", "T3OS_TIMEZONE": "UTC",
                    "T3OS_HOME": str(self.tmp / "keys"), "SSH_KEYS_FILE": str(self.tmp / "id.pub"),
                    "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull}
        self.clone = self.tmp / "clone"
        shutil.copytree(ROOT, self.clone, ignore=shutil.ignore_patterns(".git", ".cache", "__pycache__"))
        version = self.clone / "VERSION"
        version.write_text(re.sub("(?m)^commit=.*", "commit=$Format:%H$", version.read_text()))
        for args in (("init", "-q", "-b", "main"), ("add", "-A"),
                     ("-c", "user.name=x", "-c", "user.email=x@example.invalid", "commit", "-qm", "one")):
            subprocess.run(["git", "-C", str(self.clone), *args], env=self.env, check=True, capture_output=True)

    def build(self, **settings):
        result = subprocess.run([self.clone / "stick/build.sh"], env={**self.env, **settings},
                                capture_output=True, text=True, timeout=300)
        return result, self.clone / "stick/.cache/stage/t3os"

    def test_without_the_settings_the_stage_has_no_network_file(self):
        result, stage = self.build()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse((stage / "network.yaml").exists())
        settings = (stage / "settings").read_text()
        self.assertIn("\nT3OS_DISK=\n", settings)
        self.assertIn("\nT3OS_ERASE=0\n", settings)
        # The first menu entry still installs only on an empty disk.
        first = next(line for line in (stage.parent / "grub.cfg").read_text().splitlines() if line.strip().startswith("linux "))
        self.assertNotIn("t3os.erase", first)
        self.assertNotIn("@ERASE@", first)

    def test_static_ipv4_writes_a_netplan_file(self):
        result, stage = self.build(T3OS_NET_IPV4="203.0.113.10/24", T3OS_NET_GATEWAY="203.0.113.1")
        self.assertEqual(result.returncode, 0, result.stderr)
        text = (stage / "network.yaml").read_text()
        self.assertIn('      match: {name: "en*"}', text)
        self.assertIn('      match: {name: "eth*"}', text)
        self.assertIn('      addresses: ["203.0.113.10/24"]', text)
        self.assertIn('        - to: default\n          via: "203.0.113.1"\n', text)
        self.assertNotIn("on-link", text)  # the gateway is in the subnet
        self.assertIn("      dhcp4: false", text)
        self.assertIn('        addresses: ["1.1.1.1", "9.9.9.9"]', text)  # the default DNS
        if yaml:
            config = yaml.safe_load(text)["network"]
            self.assertEqual(config["version"], 2)
            for nic in ("lan", "lan-eth"):
                self.assertEqual(config["ethernets"][nic]["addresses"], ["203.0.113.10/24"])
                self.assertEqual(config["ethernets"][nic]["routes"], [{"to": "default", "via": "203.0.113.1"}])
                self.assertEqual(config["ethernets"][nic]["nameservers"]["addresses"], ["1.1.1.1", "9.9.9.9"])
                self.assertTrue(config["ethernets"][nic]["optional"])

    def test_static_ipv6_and_a_point_to_point_gateway(self):
        # A /32 address has its gateway outside the subnet, so netplan needs on-link.
        result, stage = self.build(T3OS_NET_IPV4="198.51.100.7/32", T3OS_NET_GATEWAY="198.51.100.1",
                                   T3OS_NET_IPV6="2001:db8::10/64", T3OS_NET_GATEWAY6="2001:db8::1",
                                   T3OS_NET_DNS="9.9.9.9, 149.112.112.112", T3OS_NET_IFACE="ens3")
        self.assertEqual(result.returncode, 0, result.stderr)
        text = (stage / "network.yaml").read_text()
        self.assertIn('      match: {name: "ens3"}', text)
        self.assertNotIn("en*", text)
        self.assertNotIn("lan-eth", text)  # T3OS_NET_IFACE gives one interface
        self.assertIn('      addresses: ["198.51.100.7/32", "2001:db8::10/64"]', text)
        self.assertIn('          via: "198.51.100.1"\n          on-link: true\n', text)
        self.assertIn('          via: "2001:db8::1"\n      nameservers:', text)  # in the subnet: no on-link
        self.assertNotIn('via: "2001:db8::1"\n          on-link', text)
        self.assertIn('        addresses: ["9.9.9.9", "149.112.112.112"]', text)
        if yaml:
            yaml.safe_load(text)

    def test_settings_from_the_config_file_are_used(self):
        config = self.tmp / "build.env"
        config.write_text("T3OS_DISK=/dev/vda\nT3OS_ERASE=1\n"
                          "T3OS_NET_IPV4=203.0.113.20/24\nT3OS_NET_GATEWAY=203.0.113.1\n")
        result, stage = self.build(T3OS_CONFIG=str(config))
        self.assertEqual(result.returncode, 0, result.stderr)
        settings = (stage / "settings").read_text()
        self.assertIn("\nT3OS_DISK=/dev/vda\n", settings)
        self.assertIn("\nT3OS_ERASE=1\n", settings)
        self.assertIn('"203.0.113.20/24"', (stage / "network.yaml").read_text())
        # With T3OS_ERASE=1 the first menu entry erases without a keypress.
        grub = (stage.parent / "grub.cfg").read_text()
        menu = [line for line in grub.splitlines() if line.strip().startswith("linux ")]
        self.assertEqual(len(menu), 2)  # the second entry stays for a person at the keyboard
        self.assertIn(" t3os.erase ", menu[0])
        self.assertNotIn("@", grub)
        self.assertIn(" t3os.auto ", menu[0])

    def test_bad_settings_stop_the_build_before_the_download(self):
        cases = (
            ({"T3OS_NET_IPV4": "203.0.113.10"}, "T3OS_NET_IPV4 '203.0.113.10' is not an IP address with a prefix"),
            ({"T3OS_NET_IPV4": "2001:db8::1/64", "T3OS_NET_GATEWAY": "203.0.113.1"}, "is not an IPv4 address"),
            ({"T3OS_NET_IPV4": "203.0.113.10/24"}, "T3OS_NET_GATEWAY is required with T3OS_NET_IPV4"),
            ({"T3OS_NET_GATEWAY": "203.0.113.1"}, "need T3OS_NET_IPV4 or T3OS_NET_IPV6"),
            ({"T3OS_NET_IPV4": "203.0.113.10/24", "T3OS_NET_GATEWAY": "gw.example"}, "T3OS_NET_GATEWAY 'gw.example' is not an IP address"),
            ({"T3OS_NET_IPV4": "203.0.113.10/24", "T3OS_NET_GATEWAY": "203.0.113.1", "T3OS_NET_DNS": "1.1.1.1,nope"}, "T3OS_NET_DNS 'nope' is not an IP address"),
            ({"T3OS_NET_IPV4": "203.0.113.10/24", "T3OS_NET_GATEWAY": "203.0.113.1", "T3OS_NET_IFACE": "eth0 eth1"}, "T3OS_NET_IFACE"),
            ({"T3OS_DISK": "/dev/vda; rm -rf /"}, "T3OS_DISK"),
            ({"T3OS_ERASE": "yes"}, "T3OS_ERASE must be 1 or 0"),
        )
        for settings, message in cases:
            with self.subTest(settings=settings):
                result, _ = self.build(**settings)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn(message, result.stderr)


class LateScriptTests(unittest.TestCase):
    """late.sh with a simulated target: static netplan is installed, or DHCP without it."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name).resolve()

    def run_late(self, network_yaml=None):
        tmp = Path(tempfile.mkdtemp(dir=self.tmp))
        src, target, bin_dir = tmp / "src", tmp / "target", tmp / "bin"
        shutil.copytree(STICK / "root", src / "root")
        for name in ("screen.sh", "late.sh"):
            shutil.copy(STICK / name, src / name)
        (src / "settings").write_text("T3OS_USER=tester\n")
        (src / "authorized_keys").write_text("ssh-ed25519 AAAA test\n")
        (src / "ssh_host_ed25519_key").write_text("key\n")
        (src / "ssh_host_ed25519_key.pub").write_text("ssh-ed25519 AAAA test\n")
        (src / "build-id").write_text("test-build\n")
        (src / "history.jsonl").write_text('{"kind":"install"}\n')
        if network_yaml is not None:
            (src / "network.yaml").write_text(network_yaml)
        for path in ("etc/default", "boot/grub", "etc/netplan"):
            (target / path).mkdir(parents=True, exist_ok=True)
        (target / "etc/default/grub").write_text('GRUB_CMDLINE_LINUX="console=tty9 quiet"\n')
        bin_dir.mkdir()
        write_stub(bin_dir, "curtin", "#!/bin/sh\nexit 0\n")
        write_stub(bin_dir, "install", INSTALL)
        write_stub(bin_dir, "sed", SED)
        script = (src / "late.sh").read_text().replace("src=/cdrom/t3os", 'src="$T3OS_SRC"') \
            .replace("t=/target", 't="$T3OS_TARGET"').replace('sh "$src/screen.sh" step 3 || true', ":")
        (src / "late.sh").write_text(script)
        result = subprocess.run(["sh", str(src / "late.sh")], capture_output=True, text=True, timeout=120,
                                env={"PATH": f"{bin_dir}:{os.environ['PATH']}", "T3OS_SRC": str(src),
                                     "T3OS_TARGET": str(target)})
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        files = sorted((target / "etc/netplan").iterdir())
        self.assertEqual([f.name for f in files], ["60-t3os.yaml"])
        self.assertEqual(files[0].stat().st_mode & 0o777, 0o600)
        return files[0].read_text(), target, result

    def test_static_network_yaml_replaces_dhcp(self):
        static = 'network:\n  version: 2\n  ethernets:\n    lan:\n      match: {name: "en*"}\n'
        text, _, _ = self.run_late(network_yaml=static)
        self.assertEqual(text, static)

    def test_without_static_settings_ethernet_uses_dhcp_on_en_and_eth(self):
        text, target, _ = self.run_late()
        self.assertIn('match: {name: "en*"}', text)
        self.assertIn('match: {name: "eth*"}', text)
        self.assertIn("dhcp4: true", text)
        self.assertIn("dhcp-identifier: mac", text)
        # The other files went in too, without console=tty9 in GRUB.
        self.assertIn("NOPASSWD:ALL", (target / "etc/sudoers.d/90-t3os").read_text())
        self.assertNotIn("console=tty9", (target / "etc/default/grub").read_text())


class ApplyTests(unittest.TestCase):
    """stick/apply.sh on a simulated Ubuntu 26.04 machine that already has data."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name).resolve()
        self.user = subprocess.run(["id", "-un"], capture_output=True, text=True, check=True).stdout.strip()
        self.bin = self.tmp / "bin"
        self.bin.mkdir()
        self.systemctl_log = self.tmp / "systemctl.log"
        for name, text in {"sed": SED, "id": ID, "uname": UNAME, "install": INSTALL,
                           "systemctl": f'#!/bin/sh\necho "$*" >>"{self.systemctl_log}"\n'}.items():
            write_stub(self.bin, name, text)
        # The staged t3os folder, as build.sh leaves it in stick/.cache/stage/t3os.
        self.src = self.tmp / "t3os"
        shutil.copytree(STICK / "root", self.src / "root")
        (self.src / "settings").write_text(f"T3OS_USER={self.user}\nT3OS_HOSTNAME=\nT3OS_HOSTNAME_PREFIX=t3os\n"
                                           "T3CODE_CHANNEL=stable\nT3OS_INSTALL_PING=0\nT3OS_LOCK_PASSWORD=1\n"
                                           "T3OS_DISK=\nT3OS_ERASE=0\n")
        (self.src / "authorized_keys").write_text("ssh-ed25519 NEWKEY new@example.invalid\n")
        (self.src / "ssh_host_ed25519_key").write_text("build-host-key\n")
        (self.src / "ssh_host_ed25519_key.pub").write_text("ssh-ed25519 BUILDKEY\n")
        (self.src / "build-id").write_text("20261226-000000\n")
        (self.src / "history.jsonl").write_text('{"kind":"install","build":"20261226-000000"}\n')
        # The machine that is already running, with data on it.
        self.target = self.tmp / "target"
        files = {
            "etc/os-release": 'PRETTY_NAME="Ubuntu 26.04 LTS"\nID=ubuntu\nVERSION_ID="26.04"\n',
            "etc/hostname": "my-vps\n",
            "etc/netplan/50-cloud-init.yaml": "network:\n  version: 2\n  ethernets:\n    eth0:\n      dhcp4: true\n",
            "etc/ssh/ssh_host_ed25519_key": "old-host-key\n",
            "etc/default/grub": 'GRUB_CMDLINE_LINUX="quiet"\n',
            f"home/{self.user}/.ssh/authorized_keys": "ssh-ed25519 OLDKEY old@example.invalid\n",
            f"home/{self.user}/data.txt": "precious\n",
        }
        for name, text in files.items():
            path = self.target / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text)
        (self.target / "etc/ssh/ssh_host_ed25519_key").chmod(0o600)

    def prepare(self, settings=None):
        """Write the test copy of apply.sh into the staged folder, pointed at the target."""
        if settings is not None:
            (self.src / "settings").write_text(settings)
        script = (STICK / "apply.sh").read_text().replace("\nt=/\n", '\nt="$T3OS_TARGET"\n') \
            .replace('"$t/usr/local/lib/t3os/console" "first boot pending"', "true")
        (self.src / "apply.sh").write_text(script)

    def run_apply(self, target=None, settings=None, env=None):
        self.prepare(settings)
        return subprocess.run(["sh", str(self.src / "apply.sh")], capture_output=True, text=True, timeout=120,
                              env={"PATH": f"{self.bin}:{os.environ['PATH']}", "T3OS_TARGET": str(target or self.target),
                                   "HOME": str(self.tmp), **(env or {})})

    def apply(self):
        return self.run_apply()

    def test_applies_t3os_and_keeps_the_data_the_network_and_the_name(self):
        result = self.apply()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("nothing was erased", result.stdout)
        t = self.target
        # The existing files are still there; nothing is removed.
        self.assertEqual((t / "home" / self.user / "data.txt").read_text(), "precious\n")
        self.assertIn("dhcp4: true", (t / "etc/netplan/50-cloud-init.yaml").read_text())
        self.assertFalse((t / "etc/netplan/60-t3os.yaml").exists())
        # The t3os files, the settings, and the stamps that change the first boot.
        self.assertEqual((t / "etc/t3os/build-id").read_text(), "20261226-000000\n")
        self.assertEqual((t / "var/lib/t3os/history.jsonl").read_text(), '{"kind":"install","build":"20261226-000000"}\n')
        self.assertTrue((t / "var/lib/t3os/storage.done").exists())
        settings = (t / "etc/t3os/settings").read_text()
        self.assertIn("\nT3OS_LOCK_PASSWORD=0\n", settings)  # the console password keeps working
        self.assertIn(f"\nT3OS_HOSTNAME=my-vps\n", settings)  # the machine keeps its name
        self.assertIn("NOPASSWD:ALL", (t / "etc/sudoers.d/90-t3os").read_text())
        self.assertEqual((t / "etc/sudoers.d/90-t3os").stat().st_mode & 0o777, 0o440)
        self.assertTrue((t / "usr/local/sbin/t3os-firstboot").stat().st_mode & 0o100)
        # The keys from the build are added, the ones that were there stay.
        keys = (t / "home" / self.user / ".ssh/authorized_keys").read_text()
        self.assertIn("ssh-ed25519 OLDKEY old@example.invalid\n", keys)
        self.assertIn("ssh-ed25519 NEWKEY new@example.invalid\n", keys)
        self.assertEqual((t / "home" / self.user / ".ssh/authorized_keys").stat().st_mode & 0o777, 0o600)
        # The machine keeps its own SSH host key.
        self.assertEqual((t / "etc/ssh/ssh_host_ed25519_key").read_text(), "old-host-key\n")
        # The first boot runs on the next start, with the same units as a new install.
        log = self.systemctl_log.read_text()
        self.assertIn("daemon-reload", log)
        self.assertIn("enable t3os-firstboot.service t3os-wifi.service hw-watchdog-load.service net-watchdog.timer "
                      "chrony-wait.service cpu-performance.service t3os-kernel-check.service t3os-firewall.service", log)
        self.assertIn("mask sleep.target suspend.target hibernate.target hybrid-sleep.target suspend-then-hibernate.target", log)
        self.assertIn("mask tmp.mount", log)

    def test_the_builds_host_key_is_used_only_when_there_is_none(self):
        (self.target / "etc/ssh/ssh_host_ed25519_key").unlink()
        result = self.apply()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual((self.target / "etc/ssh/ssh_host_ed25519_key").read_text(), "build-host-key\n")

    def test_stops_before_changing_anything_on_the_wrong_machine(self):
        good = f"T3OS_USER={self.user}\nT3OS_HOSTNAME=\nT3OS_LOCK_PASSWORD=1\n"
        cases = (
            ("wrong release", {"etc/os-release": 'ID=ubuntu\nVERSION_ID="24.04"\n'}, None, "needs Ubuntu 26.04"),
            ("arm", {}, {"FAKE_ARCH": "aarch64"}, "64-bit Intel or AMD"),
            ("no user", {}, None, "there is no user 'nobody-here'"),
            ("already applied", {"etc/t3os/build-id": "old\n"}, None, "already applied"),
        )
        for name, files, env, message in cases:
            with self.subTest(case=name):
                target = self.tmp / f"target-{name.replace(' ', '-')}"
                shutil.copytree(self.target, target)
                for path, text in files.items():
                    (target / path).parent.mkdir(parents=True, exist_ok=True)
                    (target / path).write_text(text)
                settings = good.replace(self.user, "nobody-here") if name == "no user" else good
                result = self.run_apply(target=target, settings=settings, env=env)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn(message, result.stderr)
                if name == "already applied":
                    self.assertEqual((target / "etc/t3os/build-id").read_text(), "old\n")
                else:
                    # Nothing was changed: no t3os settings and no stamps.
                    self.assertFalse((target / "etc/t3os/settings").exists())
                    self.assertFalse((target / "var/lib/t3os/storage.done").exists())


if __name__ == "__main__":
    unittest.main()
