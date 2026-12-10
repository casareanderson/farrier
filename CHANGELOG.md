# Changelog

## Unreleased — VM snapshots

- **VM snapshots with `qm`.** New per-host `guest: lxc | vm` (default `lxc`). With `guest: vm`, `apply` snapshots with
  `qm snapshot <vmid> farrier-<timestamp>` on the node, and the report and the `apt failed` hint carry
  `qm rollback`. Before, every guest got `pct snapshot`, which fails on a VM (so `apply` stopped before patching).
  The VM snapshot is disk-only (no `--vmstate`).
- `guest` is validated with the other keys: anything but `lxc` or `vm` is an error before any connection.
- Tests: `qm` snapshot target and order, rollback hint, failed snapshot stops the run, bad `guest` values.

## Unreleased — safety enforced at apply

Security fixes: the hard rules in [docs/SAFETY.md](docs/SAFETY.md) were partly only printed by `plan`. They are now
enforced by `apply`.

- Protected packages now include versioned kernel and bootloader names (`linux-image-6.1.0-28-amd64`,
  `proxmox-kernel-6.8.12-4-pve`, `grub-efi-amd64`), `proxmox-default-kernel`, and names with an architecture
  qualifier (`libc6:amd64`); before, only the bare names matched.
- **`NEVER_REMOVE` enforced in `apply`.** `apply` re-plans right before it changes anything (before the snapshot) and
  refuses if a removal matches. `--yes` / `YES` can't override it. `autoremove --purge` is simulated after the
  upgrade and skipped if it would remove a protected package. `main` no longer prompts for a REFUSED plan.
- **Approved plan is pinned.** Each plan has a hash over its apt install/remove set (+ npm/pip lists when enabled).
  `YES` / `--yes` approve that hash; new `--hash <h>` approves a plan reviewed earlier. `apply` aborts, with nothing
  changed, if the re-plan's hash differs. The upgrade no longer runs a second `apt-get update`.
- **Config fails closed.** A config file that exists but can't be parsed, a missing PyYAML when a config file exists,
  a non-boolean `sudo`/`hypervisor`/`npm`/`pip`, or a malformed host entry is now an error (it used to fall back to
  an empty config, which could auto-reboot a `hypervisor: true` node).
- **Hypervisor detected on the box.** `plan` and `apply` probe for `pveversion` / `/etc/pve`; a detected Proxmox box
  (or a failed probe) is never auto-rebooted, whatever the config says.
- **Per-host lock.** A second `apply` for the same target is refused (`fcntl` lock in `~/.cache/farrier/` or
  `$FARRIER_LOCK_DIR`; local to one machine). The lock is keyed on the host part, so `root@box` and `admin@box`
  share it; two different ssh aliases for one box do not.
- **npm/pip opt-in.** New per-host `npm: true` / `pip: true` (default off). When on, they are scanned, shown in the
  plan and covered by the hash; pip upgrades only the packages the plan listed. The pip scan now uses `pip3`, the
  same interpreter `apply` upgrades with.
- **Input validation.** `vmid` must be digits; `node` and `ssh` must be `[user@]host` (no leading `-`), checked
  at load and again in `apply`, before they reach a remote shell or an ssh argv.
- The `apt failed` rollback hint now includes the node (`pct rollback <vmid> <snap> on <node>`), matching the success
  report; a host without a snapshot says so in the report.
- Docstring no longer claims docker support (there is no docker code).
- Tests (`tests/test_farrier.py`, pytest with a fake `ssh`) and CI (`.github/workflows/ci.yml`, Python 3.12).
