"""farrier tests. No real host is ever contacted: `ssh` is replaced by a fake that answers from canned output."""
import importlib.machinery
import importlib.util
import os
import re
import sys

import pytest

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPT = os.path.join(HERE, "..", "farrier")


def load():
    loader = importlib.machinery.SourceFileLoader("farrier_mod", SCRIPT)
    spec = importlib.util.spec_from_loader("farrier_mod", loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


APT_SIM = """Reading package lists...
Inst sqlite3 [3.40.1-2] (3.40.1-2+deb12u1 Debian-Security:12/stable-security [amd64])
Inst libsqlite3-0 [3.40.1-2] (3.40.1-2+deb12u1 Debian-Security:12/stable-security [amd64])
Conf sqlite3 (3.40.1-2+deb12u1 Debian-Security:12/stable-security [amd64])
"""
APT_SIM_DRIFT = APT_SIM + "Inst openssl [3.0.11-1] (3.0.15-1 Debian-Security:12/stable-security [amd64])\n"
APT_SIM_BAD = APT_SIM + "Remv openssh-server [1:9.2p1-2]\nRemv systemd [252.30-1]\n"
WRITE_MARKERS = ("pct snapshot", "qm snapshot", "apt-get -y", "npm update", "pip3 install", "systemctl reboot")


class FakeSSH:
    """Records every (host, cmd) and answers by matching the command text."""

    def __init__(self, apt=APT_SIM, apt_later=None, hypervisor=False, reboot_required=False, apt_rc=0,
                 npm_out="", pip_out="", snap_rc=0):
        self.calls = []
        self.apt, self.apt_later = apt, apt_later
        self.hypervisor, self.reboot_required, self.apt_rc = hypervisor, reboot_required, apt_rc
        self.npm_out, self.pip_out = npm_out, pip_out
        self.sims = 0
        self.snap_rc = snap_rc

    def __call__(self, host, cmd, timeout=600):
        self.calls.append((host, cmd))
        if "apt-get -s full-upgrade" in cmd:
            self.sims += 1
            return 0, (self.apt_later if self.apt_later is not None and self.sims > 1 else self.apt)
        if "apt-get -s autoremove" in cmd:
            return 0, "Reading package lists...\n"
        if "pveversion" in cmd:
            return 0, "__HYPERVISOR__\n" if self.hypervisor else "__PLAIN__\n"
        if "npm outdated" in cmd:
            return 0, self.npm_out
        if "pip3 list --outdated" in cmd:
            return 0, self.pip_out
        if "pct snapshot" in cmd or "qm snapshot" in cmd:
            return self.snap_rc, "snapshot failed: no such guest\n" if self.snap_rc else ""
        if "full-upgrade" in cmd:
            return self.apt_rc, "E: Sub-process /usr/bin/dpkg returned an error code (1)\n" if self.apt_rc else "ok\n"
        if "reboot-required" in cmd:
            return 0, "__REBOOT_REQUIRED__\n" if self.reboot_required else ""
        return 0, ""

    def cmds(self):
        return [c for _, c in self.calls]

    def writes(self):
        return [c for c in self.cmds() if any(m in c for m in WRITE_MARKERS)]

    def rebooted(self):
        return any("systemctl reboot" in c for c in self.cmds())


@pytest.fixture
def f(monkeypatch, tmp_path):
    mod = load()
    monkeypatch.setenv("FARRIER_LOCK_DIR", str(tmp_path / "locks"))
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(mod.subprocess, "run", lambda *a, **k: pytest.fail("real subprocess.run called"))
    return mod


def host(**kw):
    h = {"ssh": "root@192.0.2.10", "sudo": False, "hypervisor": False, "npm": False, "pip": False}
    h.update(kw)
    return h


# --- NEVER_REMOVE at apply -------------------------------------------------------------------------------------

def test_removal_of_critical_packages_refused_before_any_write(f, monkeypatch):
    fake = FakeSSH(apt=APT_SIM_BAD)
    monkeypatch.setattr(f, "ssh", fake)
    h = host(vmid="101", node="pve@192.0.2.1")
    with pytest.raises(RuntimeError, match=r"REFUSED.*openssh-server.*systemd"):
        f.apply(h, approved="whatever-was-approved")
    assert fake.writes() == []
    assert not any("pct snapshot" in c for c in fake.cmds())


def test_removal_refused_even_with_matching_hash(f, monkeypatch):
    fake = FakeSSH(apt=APT_SIM_BAD)
    monkeypatch.setattr(f, "ssh", fake)
    h = host()
    good = f.scan(h)["hash"]   # the hash of the bad plan itself: approving it must still not apply it
    fake.calls.clear()
    with pytest.raises(RuntimeError, match="REFUSED"):
        f.apply(h, approved=good)
    assert fake.writes() == []


def test_main_yes_refuses_bad_plan_without_applying(f, monkeypatch, capsys):
    fake = FakeSSH(apt=APT_SIM_BAD)
    monkeypatch.setattr(f, "ssh", fake)
    assert f.main(["apply", "root@192.0.2.10", "--yes"]) == 1
    assert "REFUSED" in capsys.readouterr().out
    assert fake.writes() == []


# --- plan/apply drift ------------------------------------------------------------------------------------------

def test_drift_between_plan_and_apply_aborts(f, monkeypatch):
    fake = FakeSSH(apt=APT_SIM, apt_later=APT_SIM_DRIFT)
    monkeypatch.setattr(f, "ssh", fake)
    h = host(vmid="101", node="pve@192.0.2.1")
    approved = f.scan(h)["hash"]
    fake.calls.clear()
    with pytest.raises(RuntimeError, match="plan changed since it was approved"):
        f.apply(h, approved=approved)
    assert fake.writes() == []


def test_matching_plan_applies_without_second_apt_update(f, monkeypatch):
    fake = FakeSSH()
    monkeypatch.setattr(f, "ssh", fake)
    h = host()
    approved = f.scan(h)["hash"]
    fake.calls.clear()
    out = f.apply(h, approved=approved)
    assert f"plan {approved}" in out
    upgrade = [c for c in fake.cmds() if "apt-get -y" in c and "full-upgrade" in c]
    assert len(upgrade) == 1 and "apt-get update" not in upgrade[0]


def test_apply_without_approval_refused(f, monkeypatch):
    fake = FakeSSH()
    monkeypatch.setattr(f, "ssh", fake)
    with pytest.raises(RuntimeError, match="no approved plan"):
        f.apply(host(), approved=None)
    assert fake.calls == []


def test_main_prompt_approves_the_shown_hash(f, monkeypatch, capsys):
    fake = FakeSSH(apt=APT_SIM, apt_later=APT_SIM_DRIFT)
    monkeypatch.setattr(f, "ssh", fake)
    monkeypatch.setattr("builtins.input", lambda _p: "YES")
    assert f.main(["apply", "root@192.0.2.10"]) == 1
    assert "plan changed since it was approved" in capsys.readouterr().err
    assert fake.writes() == []


# --- config fails closed ---------------------------------------------------------------------------------------

def test_unreadable_config_exits(f):
    open("farrier.conf", "w").write("hosts:\n  pve:\n    ssh: root@192.0.2.1\n   hypervisor: true\n")  # bad indent
    with pytest.raises(SystemExit, match="can't read"):
        f.load_host("pve")


def test_config_typo_in_bool_exits(f):
    open("farrier.conf", "w").write("hosts:\n  pve:\n    ssh: root@192.0.2.1\n    hypervisor: ture\n")
    with pytest.raises(SystemExit, match="hypervisor"):
        f.load_host("pve")


def test_pyyaml_missing_with_config_present_exits(f, monkeypatch):
    open("farrier.conf", "w").write("hosts:\n  pve:\n    ssh: root@192.0.2.1\n    hypervisor: true\n")
    monkeypatch.setitem(sys.modules, "yaml", None)   # makes `import yaml` raise ImportError
    with pytest.raises(SystemExit, match="PyYAML"):
        f.load_host("pve")


def test_no_config_and_no_pyyaml_still_works(f, monkeypatch):
    monkeypatch.setitem(sys.modules, "yaml", None)
    assert f.load_host("root@192.0.2.10")["ssh"] == "root@192.0.2.10"


def test_good_config_loads(f):
    open("farrier.conf", "w").write("hosts:\n  pve:\n    ssh: root@192.0.2.1\n    hypervisor: true\n"
                                    "  ct:\n    ssh: root@192.0.2.11\n    vmid: 101\n    node: pve@192.0.2.1\n")
    assert f.load_host("pve")["hypervisor"] is True
    ct = f.load_host("ct")
    assert ct["vmid"] == "101" and ct["npm"] is False and ct["pip"] is False


# --- hypervisor -------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("cfg", [{"hypervisor": False}, {}])
def test_detected_hypervisor_never_reboots(f, monkeypatch, cfg):
    fake = FakeSSH(hypervisor=True, reboot_required=True)
    monkeypatch.setattr(f, "ssh", fake)
    h = host()
    h.pop("hypervisor")
    h.update(cfg)
    approved = f.scan(h)["hash"]
    out = f.apply(h, approved=approved)
    assert "NOT done automatically" in out
    assert not fake.rebooted()


def test_plan_shows_detected_hypervisor(f, monkeypatch):
    monkeypatch.setattr(f, "ssh", FakeSSH(hypervisor=True))
    assert "hypervisor: detected on the box" in f.plan(host())


def test_probe_failure_counts_as_hypervisor(f, monkeypatch):
    monkeypatch.setattr(f, "ssh", lambda host, cmd, timeout=600: (255, "ssh: connect timed out"))
    assert f.detect_hypervisor(host()) is True


def test_plain_host_still_reboots_when_required(f, monkeypatch):
    fake = FakeSSH(hypervisor=False, reboot_required=True)
    monkeypatch.setattr(f, "ssh", fake)
    h = host()
    out = f.apply(h, approved=f.scan(h)["hash"])
    assert "reboot: issued" in out
    assert fake.rebooted()


def test_configured_hypervisor_never_reboots(f, monkeypatch):
    fake = FakeSSH(hypervisor=False, reboot_required=True)
    monkeypatch.setattr(f, "ssh", fake)
    h = host(hypervisor=True)
    f.apply(h, approved=f.scan(h)["hash"])
    assert not fake.rebooted()


# --- lock -------------------------------------------------------------------------------------------------------

def test_concurrent_apply_refused(f, monkeypatch):
    fake = FakeSSH()
    monkeypatch.setattr(f, "ssh", fake)
    h = host()
    with f.host_lock(h):
        with pytest.raises(RuntimeError, match="already running"):
            f.apply(h, approved="abc")
    assert fake.calls == []


def test_lock_ignores_ssh_user(f, monkeypatch):
    fake = FakeSSH()
    monkeypatch.setattr(f, "ssh", fake)
    with f.host_lock(host(ssh="root@192.0.2.20")):
        with pytest.raises(RuntimeError, match="already running"):
            f.apply(host(ssh="admin@192.0.2.20"), approved="abc")
    assert fake.calls == []


def test_lock_released_after_apply(f, monkeypatch):
    monkeypatch.setattr(f, "ssh", FakeSSH())
    h = host()
    f.apply(h, approved=f.scan(h)["hash"])
    with f.host_lock(h):
        pass


# --- npm / pip opt-in -------------------------------------------------------------------------------------------

def test_npm_pip_not_run_unless_enabled(f, monkeypatch):
    fake = FakeSSH(npm_out="lodash@4.17.21@lodash@4.17.21 (/srv/app)\n", pip_out="requests==2.31.0\n")
    monkeypatch.setattr(f, "ssh", fake)
    h = host()
    text = f.plan(h)
    assert "not managed" in text
    out = f.apply(h, approved=f.scan(h)["hash"])
    assert not any("npm" in c or "pip3" in c for c in fake.cmds())
    assert "npm" not in out and "pip" not in out


def test_npm_pip_planned_and_run_when_enabled(f, monkeypatch):
    fake = FakeSSH(npm_out="lodash@4.17.21@lodash@4.17.21 (/srv/app)\n", pip_out="requests==2.31.0\n")
    monkeypatch.setattr(f, "ssh", fake)
    h = host(npm=True, pip=True)
    text = f.plan(h)
    assert "npm: 1 outdated" in text and "pip: 1 outdated" in text
    out = f.apply(h, approved=f.scan(h)["hash"])
    assert any("npm update" in c for c in fake.cmds())
    assert any(c.startswith("pip3 install --upgrade requests") for c in fake.cmds())
    assert "npm updated" in out and "pip updated" in out


def test_enabling_pip_changes_the_hash(f, monkeypatch):
    monkeypatch.setattr(f, "ssh", FakeSSH(pip_out="requests==2.31.0\n"))
    assert f.scan(host())["hash"] != f.scan(host(pip=True))["hash"]


# --- validation -------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("vmid", ["101; reboot", "1 2", "", "abc", "-1", True])
def test_bad_vmid_rejected(f, monkeypatch, vmid):
    fake = FakeSSH()
    monkeypatch.setattr(f, "ssh", fake)
    with pytest.raises(SystemExit, match="vmid"):
        f.apply(host(vmid=vmid, node="pve@192.0.2.1"), approved="abc")
    assert fake.calls == []


@pytest.mark.parametrize("node", ["pve;id", "-oProxyCommand=x", "pve host", "pve@$(id)", "-Fx@pve"])
def test_bad_node_rejected(f, node):
    with pytest.raises(SystemExit, match="node"):
        f.validate_host(host(vmid="101", node=node))


def test_bad_vmid_in_config_rejected(f):
    open("farrier.conf", "w").write("hosts:\n  ct:\n    ssh: root@192.0.2.11\n    vmid: \"101 && id\"\n")
    with pytest.raises(SystemExit, match="vmid"):
        f.load_host("ct")


# --- rollback hint ----------------------------------------------------------------------------------------------

def test_failed_apt_prints_matching_rollback(f, monkeypatch):
    fake = FakeSSH(apt_rc=100)
    monkeypatch.setattr(f, "ssh", fake)
    h = host(vmid="101", node="pve@192.0.2.1")
    approved = f.scan(h)["hash"]
    with pytest.raises(RuntimeError) as e:
        f.apply(h, approved=approved)
    snaps = [re.search(r"pct snapshot 101 (\S+)", c) for c in fake.cmds()]
    snap = next(m.group(1) for m in snaps if m)
    assert f"rollback: pct rollback 101 {snap} on pve@192.0.2.1" in str(e.value)
    snap_host = next(h_ for h_, c in fake.calls if "pct snapshot" in c)
    assert snap_host == "pve@192.0.2.1"


def test_never_remove_covers_versioned_kernels():
    nr = load().NEVER_REMOVE
    for pkg in ("linux-image-6.1.0-28-amd64", "proxmox-kernel-6.8.12-4-pve", "pve-kernel-5.15", "grub-efi-amd64",
                "grub-pc", "linux-image", "systemd", "openssh-server", "libc6", "proxmox-ve", "libc6:amd64",
                "systemd:amd64", "proxmox-default-kernel", "linux-image-6.1.0-28-amd64:amd64"):
        assert nr.match(pkg), pkg
    for pkg in ("systemd-timesyncd", "sudo-ldap", "linux-headers-6.1.0-28-amd64", "libc6-dev", "nginx", "libc6-dev:amd64"):
        assert not nr.match(pkg), pkg


# --- VM (qm) snapshots ------------------------------------------------------------------------------------------

def test_vm_guest_snapshots_with_qm_on_the_node(f, monkeypatch):
    fake = FakeSSH()
    monkeypatch.setattr(f, "ssh", fake)
    h = host(vmid="200", node="pve@192.0.2.1", guest="vm")
    out = f.apply(h, approved=f.scan(h)["hash"])
    snaps = [(h_, c) for h_, c in fake.calls if "snapshot" in c]
    assert len(snaps) == 1
    node, cmd = snaps[0]
    assert node == "pve@192.0.2.1" and re.match(r"^qm snapshot 200 farrier-\d{12} --description 'farrier'$", cmd)
    assert not any("pct " in c for c in fake.cmds())
    snap = cmd.split()[3]
    assert f"rollback: qm rollback 200 {snap} on pve@192.0.2.1" in out
    # the snapshot comes before the first write to the guest
    i_snap = fake.cmds().index(cmd)
    i_apt = next(i for i, c in enumerate(fake.cmds()) if "apt-get -y" in c)
    assert i_snap < i_apt


def test_lxc_is_still_the_default(f, monkeypatch):
    fake = FakeSSH()
    monkeypatch.setattr(f, "ssh", fake)
    h = host(vmid="101", node="pve@192.0.2.1")
    out = f.apply(h, approved=f.scan(h)["hash"])
    assert any(c.startswith("pct snapshot 101 ") for c in fake.cmds())
    assert not any("qm " in c for c in fake.cmds())
    assert "rollback: pct rollback 101 " in out


def test_failed_vm_snapshot_stops_before_patching(f, monkeypatch):
    fake = FakeSSH(snap_rc=2)
    monkeypatch.setattr(f, "ssh", fake)
    h = host(vmid="200", node="pve@192.0.2.1", guest="vm")
    with pytest.raises(RuntimeError, match="snapshot failed, NOT patching"):
        f.apply(h, approved=f.scan(h)["hash"])
    assert [c for c in fake.writes() if "snapshot" not in c] == []


def test_failed_apt_on_vm_prints_qm_rollback(f, monkeypatch):
    fake = FakeSSH(apt_rc=100)
    monkeypatch.setattr(f, "ssh", fake)
    h = host(vmid="200", node="pve@192.0.2.1", guest="vm")
    with pytest.raises(RuntimeError) as e:
        f.apply(h, approved=f.scan(h)["hash"])
    snap = next(re.search(r"qm snapshot 200 (\S+)", c).group(1) for c in fake.cmds() if "qm snapshot" in c)
    assert f"rollback: qm rollback 200 {snap} on pve@192.0.2.1" in str(e.value)


@pytest.mark.parametrize("guest", ["qemu", "VM", "", None, "vm; id", True])
def test_bad_guest_rejected_before_any_connection(f, monkeypatch, guest):
    fake = FakeSSH()
    monkeypatch.setattr(f, "ssh", fake)
    with pytest.raises(SystemExit, match="guest"):
        f.apply(host(vmid="200", node="pve@192.0.2.1", guest=guest), approved="abc")
    assert fake.calls == []


def test_guest_vm_from_config(f):
    open("farrier.conf", "w").write("hosts:\n  vm:\n    ssh: root@192.0.2.12\n    vmid: 200\n"
                                    "    node: pve@192.0.2.1\n    guest: vm\n"
                                    "  bad:\n    ssh: root@192.0.2.13\n    vmid: 201\n    guest: kvm\n")
    assert f.load_host("vm")["guest"] == "vm"
    with pytest.raises(SystemExit, match="guest"):
        f.load_host("bad")
