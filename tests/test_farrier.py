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
WRITE_MARKERS = ("pct snapshot", "apt-get -y", "npm update", "pip3 install", "systemctl reboot")


class FakeSSH:
    """Records every (host, cmd) and answers by matching the command text."""

    def __init__(self, apt=APT_SIM, apt_later=None, hypervisor=False, reboot_required=False, apt_rc=0,
                 npm_out="", pip_out=""):
        self.calls = []
        self.apt, self.apt_later = apt, apt_later
        self.hypervisor, self.reboot_required, self.apt_rc = hypervisor, reboot_required, apt_rc
        self.npm_out, self.pip_out = npm_out, pip_out
        self.sims = 0
        self.known_hosts = []

    def __call__(self, host, cmd, timeout=600, known_hosts=None):
        self.calls.append((host, cmd))
        self.known_hosts.append(known_hosts)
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
        if "pct snapshot" in cmd:
            return 0, ""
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
    monkeypatch.setattr(f, "ssh", lambda host, cmd, timeout=600, known_hosts=None: (255, "ssh: connect timed out"))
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


# --- host-key pinning -------------------------------------------------------------------------------------------

class FakeLocal:
    """Stands in for the local `ssh -G` / `ssh-keygen -F` / `ssh` runs inside the real ssh()."""

    def __init__(self, pinned=("192.0.2.10",), ssh_g=None):
        self.argvs = []
        self.pinned, self.ssh_g = set(pinned), ssh_g

    def __call__(self, argv, **_kw):
        self.argvs.append(argv)
        if argv[:2] == ["ssh", "-G"]:
            target = argv[2].rsplit("@", 1)[-1]
            out = self.ssh_g if self.ssh_g is not None else f"user root\nhostname {target}\nport 22\n"
            return _Proc(0, out)
        if argv[:2] == ["ssh-keygen", "-F"]:
            hit = argv[2] in self.pinned
            return _Proc(0 if hit else 1, f"# Host {argv[2]} found: line 1\n{argv[2]} ssh-ed25519 AAAA\n" if hit else "")
        if argv[0] == "ssh":
            return _Proc(0, "__PLAIN__\n")
        pytest.fail(f"unexpected local command {argv}")

    def connects(self):
        return [a for a in self.argvs if a[0] == "ssh" and a[1] != "-G"]


class _Proc:
    def __init__(self, rc, out):
        self.returncode, self.stdout, self.stderr = rc, out, ""


@pytest.fixture
def kh(tmp_path):
    p = tmp_path / "known_hosts"
    p.write_text("192.0.2.10 ssh-ed25519 AAAA\n")
    return str(p)


def test_pinned_argv_is_strict():
    argv = load().pinned_ssh_argv("root@192.0.2.10", "/x/known_hosts")
    assert "StrictHostKeyChecking=yes" in argv and "UserKnownHostsFile=/x/known_hosts" in argv
    assert "GlobalKnownHostsFile=/dev/null" in argv and "UpdateHostKeys=no" in argv
    assert not any("accept-new" in a or "StrictHostKeyChecking=no" in a for a in argv)
    assert argv[-1] == "root@192.0.2.10"


def test_pinned_host_connects_with_strict_argv(f, monkeypatch, kh):
    local = FakeLocal()
    monkeypatch.setattr(f.subprocess, "run", local)
    rc, out = f.ssh("root@192.0.2.10", "true", known_hosts=kh)
    assert rc == 0
    (argv,) = local.connects()
    assert f"UserKnownHostsFile={kh}" in argv and "StrictHostKeyChecking=yes" in argv and argv[-1] == "true"
    assert ["ssh-keygen", "-F", "192.0.2.10", "-f", kh] in local.argvs


def test_unpinned_host_refused_before_connecting(f, monkeypatch, kh):
    local = FakeLocal(pinned=())
    monkeypatch.setattr(f.subprocess, "run", local)
    with pytest.raises(RuntimeError, match="no pinned host key for 192.0.2.10"):
        f.ssh("root@192.0.2.10", "true", known_hosts=kh)
    assert local.connects() == []


def test_missing_known_hosts_file_refused(f, monkeypatch, tmp_path):
    local = FakeLocal()
    monkeypatch.setattr(f.subprocess, "run", local)
    with pytest.raises(RuntimeError, match="not found"):
        f.ssh("root@192.0.2.10", "true", known_hosts=str(tmp_path / "nope"))
    assert local.argvs == []


def test_unresolvable_target_refused(f, monkeypatch, kh):
    local = FakeLocal(ssh_g="")
    monkeypatch.setattr(f.subprocess, "run", local)
    with pytest.raises(RuntimeError, match="can't resolve"):
        f.ssh("root@192.0.2.10", "true", known_hosts=kh)
    assert local.connects() == []


def test_pin_lookup_uses_port_and_alias(f, monkeypatch, kh):
    local = FakeLocal(pinned=("[192.0.2.10]:2222",), ssh_g="hostname 192.0.2.10\nport 2222\n")
    monkeypatch.setattr(f.subprocess, "run", local)
    f.ssh("box", "true", known_hosts=kh)
    local = FakeLocal(pinned=("pinned-alias",), ssh_g="hostname 192.0.2.10\nport 22\nhostkeyalias pinned-alias\n")
    monkeypatch.setattr(f.subprocess, "run", local)
    f.ssh("box", "true", known_hosts=kh)
    assert len(local.connects()) == 1


def test_unpinned_node_stops_apply_before_snapshot(f, monkeypatch, kh):
    local = FakeLocal(pinned=("192.0.2.10",))   # the guest is pinned, its node isn't
    monkeypatch.setattr(f.subprocess, "run", lambda argv, **kw: (
        _Proc(0, "Reading package lists...\n" if "full-upgrade" in argv[-1] else "__PLAIN__\n")
        if argv[0] == "ssh" and argv[1] != "-G" else local(argv, **kw)))
    h = host(vmid="101", node="pve@192.0.2.1", known_hosts=kh)
    approved = f.scan(h)["hash"]
    with pytest.raises(RuntimeError, match="no pinned host key for 192.0.2.1 "):
        f.apply(h, approved=approved)


def test_known_hosts_option_order(f, monkeypatch, tmp_path):
    monkeypatch.delenv("FARRIER_KNOWN_HOSTS", raising=False)
    assert f.known_hosts_path(host()) == str(tmp_path / "home" / ".ssh" / "known_hosts")
    monkeypatch.setenv("FARRIER_KNOWN_HOSTS", "/env/kh")
    assert f.known_hosts_path(host()) == "/env/kh"
    assert f.known_hosts_path(host(known_hosts="/conf/kh")) == "/conf/kh"


def test_run_and_snapshot_pass_the_hosts_pin_file(f, monkeypatch):
    fake = FakeSSH()
    monkeypatch.setattr(f, "ssh", fake)
    h = host(vmid="101", node="pve@192.0.2.1", known_hosts="/conf/kh")
    f.apply(h, approved=f.scan(h)["hash"])
    assert set(fake.known_hosts) == {"/conf/kh"}


@pytest.mark.parametrize("bad", ["", "  ", 5, True, ["a"]])
def test_bad_known_hosts_value_rejected(f, bad):
    with pytest.raises(SystemExit, match="known_hosts"):
        f.validate_host(host(known_hosts=bad))


def test_real_ssh_keygen_finds_a_pin(f, monkeypatch, tmp_path):
    import shutil
    import subprocess
    if not shutil.which("ssh-keygen"):
        pytest.skip("no ssh-keygen")
    kh = tmp_path / "kh"
    kh.write_text("192.0.2.10 ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIPLACEHOLDERPLACEHOLDERPLACEHOLDERPLACEHOLDE\n")

    def local(argv, **kw):
        if argv[0] == "ssh-keygen":   # subprocess.run is patched out by the fixture; Popen is the real one
            with subprocess.Popen(argv, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True) as p:
                out, _ = p.communicate(timeout=30)
            return _Proc(p.returncode, out)
        return FakeLocal()(argv, **kw)
    monkeypatch.setattr(f.subprocess, "run", local)
    f.require_pin("root@192.0.2.10", str(kh))
    with pytest.raises(RuntimeError, match="no pinned host key"):
        f.require_pin("root@192.0.2.99", str(kh))
