# farrier — setup

## SSH

`farrier` reaches boxes over `ssh` (key auth, non-interactive). Give it an SSH target:

```yaml
hosts:
  box: root@192.0.2.10
```

or just:

```bash
./farrier plan root@192.0.2.10
```

## Proxmox snapshot + rollback

To get a snapshot before every apply (and a rollback command in the report), set `vmid` + `node`:

```yaml
hosts:
  box:
    ssh: root@192.0.2.11
    vmid: "110"
    node: pve@192.0.2.1    # the Proxmox node that hosts the container
```

`farrier` runs `pct snapshot <vmid> farrier-<timestamp>` on the node first; if the upgrade fails it reports
`pct rollback <vmid> <snapshot>`.

For a VM, add `guest: vm`: the snapshot and rollback use `qm` instead of `pct`. The VM snapshot is disk-only (no
RAM state), so a rollback boots the VM cold.

```yaml
hosts:
  vmbox:
    ssh: root@192.0.2.12
    vmid: "200"
    node: pve@192.0.2.1
    guest: vm             # lxc (default) or vm
```

## Hypervisor safety

`farrier` never auto-reboots a box it detects as Proxmox (`pveversion` or `/etc/pve`). Set `hypervisor: true` as
well, and on any other kind of hypervisor:

```yaml
hosts:
  pve:
    ssh: root@192.0.2.1
    hypervisor: true
```

## npm and pip (opt-in)

apt is always managed. npm and pip are only scanned, planned and upgraded on hosts that ask for it:

```yaml
hosts:
  web:
    ssh: root@192.0.2.20
    npm: true    # npm update in every package.json dir under /srv, /opt, /var/www (depth 3)
    pip: true    # pip3 install --upgrade of the outdated packages the plan listed
```

## Config errors

If a config file exists, it must parse (and PyYAML must be installed): otherwise `farrier` exits with an error rather
than guessing. With no config file at all, a bare ssh target works without PyYAML.
