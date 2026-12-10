# farrier — safety

## The rules, and why

### Never auto-reboot a hypervisor

One Proxmox node reboot takes every guest on it down — and a node on slow disks can have a 10–15 minute IO storm
after boot. `farrier` upgrades a hypervisor but **never** reboots it; the report says a reboot is needed and you do it
in a quiet window.

A box counts as a hypervisor if it is marked `hypervisor: true` **or** if the box itself looks like Proxmox
(`pveversion` on the PATH, or `/etc/pve` exists) — `plan` and `apply` both ask it. If that probe can't get a clean
answer (ssh error, odd output), the box is treated as a hypervisor: no auto-reboot. Other hypervisors (libvirt, Xen,
…) are not detected; mark them `hypervisor: true`.

### A config file is read or the run stops

If `farrier.conf` (or `~/.config/farrier.conf`) exists, it must parse. A YAML error, a missing PyYAML, a
non-boolean `hypervisor`/`sudo`/`npm`/`pip` (e.g. `hypervisor: ture`), a `vmid` that isn't digits or a
`node`/`ssh` that isn't `[user@]host` ends the run with an error. It used to fall back to "no config", which quietly
turned a `hypervisor: true` node into a box that gets auto-rebooted.

### Refuse to remove critical packages

A plan that would remove `systemd`, `openssh-server`, `sudo`, a `proxmox-*` kernel meta, `grub` or `libc6` is refused
outright (`NEVER_REMOVE`). Those removals are how an unattended `full-upgrade` bricks a box; they are patched by hand.

This is enforced in `apply`, not only shown by `plan`: right before it touches anything (before the snapshot),
`apply` re-runs the plan and refuses if a removal matches. `--yes` and a typed `YES` can't override it. After the
upgrade, `autoremove --purge` is simulated first and skipped if it would remove one of these.

`NEVER_REMOVE` matches exact package names: versioned kernel packages (`linux-image-6.1.0-…`,
`proxmox-kernel-6.8.…`) are not on it.

### You get the plan you approved

Every plan has a hash over its exact apt install/remove set (plus the npm/pip lists on hosts that opt in). Typing
`YES` approves the hash of the plan you just read; `--yes` approves the plan computed at that moment; `--hash <h>`
approves a plan you reviewed earlier. `apply` then runs `apt-get update` + the simulation once more and aborts —
nothing changed — if the hash differs. The upgrade itself does not run `apt-get update` again, so it works from the
same package lists the check just used. Residual gap: something else on the box (e.g. the `apt-daily` timer)
refreshing the lists between the check and the upgrade, a window of seconds.

### Snapshot first, rollback always

When `vmid` + `node` are set, `farrier` snapshots before it touches anything, and the report always carries the
`pct rollback` command. On a physical host there is no snapshot — the report says so.

### One job at a time

A second `apply` for the same target while one is running is refused, so two upgrades never fight over the same box.
It's an `fcntl` lock per ssh target in `~/.cache/farrier/` (or `$FARRIER_LOCK_DIR`), taken for the whole apply. It's
local: two different machines running `farrier` against one box are not serialised.

### npm/pip are opt-in and best-effort, apt is the contract

npm and pip are off unless the host sets `npm: true` / `pip: true`. When on, they're scanned by `plan`, shown in it,
and part of the approved hash; `apply` upgrades only the pip packages the plan listed. They are still best-effort: if
apt succeeds, the patch is reported as done even if npm or pip failed — the message says which one skipped. The
snapshot covers them only on a container with `vmid` set.

### Host keys are pinned

Every ssh run uses `StrictHostKeyChecking=yes` against one known_hosts file (`UserKnownHostsFile=<file>`,
`GlobalKnownHostsFile=/dev/null`, `UpdateHostKeys=no`). Before connecting, `farrier` looks the target up in that file
(after resolving aliases and ports with `ssh -G`) and refuses if there's no entry. That goes for the `node` too.
`farrier` never adds, replaces or removes a pin: no `accept-new`, no `ssh-keyscan`, no `ssh-keygen -R`. Pin a box by
checking its key out of band (e.g. `ssh-keygen -lf /etc/ssh/ssh_host_ed25519_key.pub` on its console) and adding the
line yourself.

The file is the host's `known_hosts:` key, else `$FARRIER_KNOWN_HOSTS`, else `~/.ssh/known_hosts`.

### Validated before it reaches a shell

`vmid` must be digits; `node` and `ssh` must be `[user@]host` (letters, digits, `.`, `_`, `-`; no leading `-`).
They're checked when the config is loaded and again in `apply`, before any connection.
