# farrier

**Owner-approved patching as a standalone CLI: `farrier plan` shows a dry-run over SSH, `farrier apply` snapshots, upgrades and reports before/after plus the rollback command.**

![Real `./farrier plan myserver` run over SSH, 2026-11-09 (test target)](docs/screenshot-plan.png)

It never changes anything until you approve. `farrier` is the patcher extracted from [warden](https://github.com/casareanderson/warden): the same approve-first flow and the same hard rules, with no server needed.

![Licence: AGPL-3.0](https://img.shields.io/badge/licence-AGPL--3.0-blue) [![Buy Me a Coffee](https://raw.githubusercontent.com/casareanderson/.github/main/badges/bmc-yellow.svg)](https://buymeacoffee.com/iamc_tech)

## What it does

- Shows a dry-run before touching anything: `farrier plan` runs `apt-get -s full-upgrade` (after an `apt-get update`) over SSH and prints what would change, plus a plan hash. On hosts that opt in (`npm: true` / `pip: true`) it also runs an `npm outdated` scan of every `package.json` under `/srv`, `/opt` and `/var/www`, and `pip3 list --outdated` (`plan`, `scan`, `plan_apt`, `plan_npm`, `plan_pip`).
- Applies only the plan you approved: `apply` re-plans right before it changes anything and aborts if the plan hash differs from the one you approved (typed `YES`, `--yes`, or `--hash <h>`) (`preflight`).
- Refuses to remove critical packages, at apply time too: a plan that removes `systemd`, `openssh-server`, `sudo`, `grub`, `libc6`, `linux-image` or a `proxmox-*`/`pve-*` meta package is REFUSED in `plan` and again in `apply`, before the snapshot or any write (`NEVER_REMOVE`). `autoremove` is simulated and skipped if it would remove one of them.
- One apply per target at a time: a per-host `fcntl` lock (`host_lock`).
- Fails closed on config: a `farrier.conf` that exists but can't be parsed (or PyYAML is missing, or `hypervisor: ture`) stops the run; `vmid`, `node` and `ssh` are validated before they reach a shell (`load_host`, `validate_host`).
- Snapshots before applying: with `vmid` + `node` set, `apply` runs `pct snapshot <vmid> farrier-<timestamp>` first, and the report always carries the matching `pct rollback` command (`snapshot`, `apply`).
- Upgrades apt non-interactively and keeps your conffiles: `DEBIAN_FRONTEND=noninteractive` with `--force-confdef --force-confold`, then `autoremove --purge`.
- Handles the reboot itself: when `/var/run/reboot-required` appears it schedules `sleep 5; systemctl reboot` — but never on a host marked `hypervisor: true` or one that looks like Proxmox on the box itself (`pveversion` / `/etc/pve`; if the probe fails, no reboot), where it only warns (`detect_hypervisor`).
- Treats npm and pip as opt-in and best-effort: apt is the contract. When enabled, a failing `npm update` or `pip3 install --upgrade` is reported in the result line, not fatal (`apply`).

## Screenshots / demo

![Real plan run, 2026-11-09: apt simulate found 3 upgradable (sqlite3, libsqlite3-0, linux-libc-dev), nothing to remove, no npm or pip lines to print.](docs/screenshot-plan.png)

![`./farrier -h` usage output, same machine and date.](docs/screenshot-help.png)

## Quick start

Prerequisites: Python 3 (any modern version), an `ssh` client, and SSH key access to the boxes you patch. PyYAML is needed only for `farrier.conf` — a plain ssh string works without it, but if a config file exists and PyYAML is missing, `farrier` stops with an error.

```bash
git clone https://github.com/casareanderson/farrier.git
cd farrier
pip install pyyaml   # needed once you use farrier.conf (named hosts)
./farrier -h
```

Success looks like the usage output in the screenshots above. Plan against a box with nothing configured:

```bash
./farrier plan root@192.0.2.10
```

## Usage

```bash
./farrier plan myserver            # dry-run: what would change
./farrier plan root@192.0.2.10     # bare ssh string, no config at all
./farrier apply myserver --yes     # snapshot, apply, report + rollback
./farrier apply mycontainer        # safe: prints the plan, asks for YES
./farrier apply myserver --hash 00a1069a0086a076   # apply exactly the plan you reviewed, or nothing
```

`apply` keeps the approve-first flow: without `--yes` it prints the plan and waits for the literal word `YES`; anything else ends with "not applied." (`main`). A plan that is REFUSED never gets the prompt. Example output — the plan from the screenshot, in the current format (the screenshot predates the hash and opt-in lines):

```
plan for myserver:
  apt: 3 to upgrade/install, 0 to REMOVE
    sqlite3, libsqlite3-0, linux-libc-dev
  npm / pip: not managed on this host (opt in with `npm: true` / `pip: true`)
  plan hash: <16 hex chars>
```

npm and pip lines appear only on hosts that opt in, and only when those scans find something. See [docs/EXAMPLES.md](docs/EXAMPLES.md) for a Proxmox LXC recipe and a nightly cron round.

## Configuration

`farrier` reads `farrier.conf` in the current directory, then `~/.config/farrier.conf` (first one found wins). A host is an SSH target; the YAML form is optional. [docs/SETUP.md](docs/SETUP.md) has the full setup.

| Key | Default | What it does |
|---|---|---|
| `ssh` | the host argument | SSH target, e.g. `root@192.0.2.10` |
| `sudo` | `false` | wrap each remote command in `sudo sh -c` |
| `vmid` | — | Proxmox container ID; enables snapshot + rollback |
| `known_hosts` | `$FARRIER_KNOWN_HOSTS`, else `~/.ssh/known_hosts` | the pinned host keys for this host and its `node`; no entry = refused |
| `node` | the `ssh` target | the Proxmox node that hosts the container |
| `hypervisor` | `false` | `true` = upgrade the box but never auto-reboot it (a Proxmox box is also detected on its own) |
| `npm` | `false` | `true` = scan, plan and `npm update` projects under `/srv`, `/opt`, `/var/www` |
| `pip` | `false` | `true` = scan, plan and `pip3 install --upgrade` the outdated packages the plan listed |

`vmid` must be digits; `ssh` and `node` must be `[user@]host`. Booleans must be real YAML booleans. Anything else is an error, not a default.

Example (`farrier.conf.example`):

```yaml
hosts:
  myserver:
    ssh: root@192.0.2.10        # documentation IP
    sudo: false
    hypervisor: false
  mycontainer:
    ssh: root@192.0.2.11
    vmid: "101"
    node: pve@192.0.2.1
```

## How it works

`farrier` is one Python file. Every command opens a non-interactive SSH session (`ssh -o BatchMode=yes`, key auth, `StrictHostKeyChecking=yes` against one known_hosts file) to the target, and refuses a target or node whose host key isn't pinned there; `sudo: true` wraps the remote command in `sudo sh -c`. `plan` only reads: an apt dry-run, a hypervisor probe, and (when enabled) an npm scan and a pip scan; it prints a hash of the package set. `apply` takes a per-host lock, re-plans and refuses on a critical removal or a hash that isn't the approved one, then snapshots (when `vmid` is set), runs apt non-interactively (no second `apt-get update`), a checked `autoremove`, then npm and pip as best-effort when enabled, decides about the reboot and prints the rollback command.

```mermaid
flowchart LR
    A[ssh target<br/>or farrier.conf entry] --> B[farrier plan]
    B --> C[apt-get -s full-upgrade]
    B --> D[npm outdated scan<br/>if npm: true]
    B --> E[pip3 list --outdated<br/>if pip: true]
    C --> F{would remove<br/>systemd / sudo / grub<br/>or a kernel meta?}
    F -- yes --> G[REFUSED: patch by hand]
    F -- no --> H[print plan + hash]
    A --> I[farrier apply<br/>per-host lock]
    I --> I2[re-plan]
    I2 --> F2{critical removal, or<br/>hash != approved?}
    F2 -- yes --> G2[refused, nothing changed]
    F2 -- no --> J{snapshot?<br/>vmid + node set}
    J -- yes --> K[pct snapshot farrier-&lt;timestamp&gt;]
    K --> L[apt full-upgrade<br/>noninteractive + autoremove]
    J -- no --> L
    L --> M{reboot-required?}
    M -- yes, hypervisor<br/>configured or detected --> N[report: reboot in a quiet window]
    M -- yes, normal --> O[sleep 5; systemctl reboot]
    M -- no --> P[report patched]
    L --> Q[npm update + pip3 upgrade<br/>opt-in, best-effort, non-fatal]
    Q --> P
    P --> R[rollback command in the report]
```

Project structure:

```
farrier/
├── farrier                # CLI: plan/apply, snapshot, apt/npm/pip, reboot
├── farrier.conf.example   # named hosts: ssh, sudo, vmid, node, hypervisor, npm, pip
├── tests/test_farrier.py  # pytest, fake ssh: no real host is contacted
├── .github/workflows/ci.yml  # pytest on Python 3.12
├── CHANGELOG.md
├── docs/
│   ├── SETUP.md           # ssh, snapshot + rollback, hypervisor safety
│   ├── EXAMPLES.md        # dry-run, apply, Proxmox LXC, cron recipe
│   ├── SAFETY.md          # the hard rules and why
│   ├── screenshot-plan.png   # real plan run (2026-11-09)
│   └── screenshot-help.png   # usage output (2026-11-09)
└── LICENSE                # AGPL-3.0
```

## Status, limits and real results

- Verified 2026-11-09: `./farrier -h` prints usage and exits 0. `./farrier plan myserver` over SSH against a live test target printed the plan above and exited 0 (apt simulate: 3 upgradable, 0 removals; no npm projects under `/srv`, `/opt`, `/var/www`).
- `apply` was not run in the test environment — it upgrades the target and may reboot it. The Proxmox snapshot/rollback path needs a real `vmid`/`node` and is unmeasured; the code is in `snapshot()` and `apply()`.
- The pip scan (only on hosts with `pip: true`) can silently report nothing: pip 24.0 (Debian, Python 3.12.3, 2026-11-09) rejects `pip list --outdated --format=freeze` — the combination errors with "List format 'freeze' cannot be used with the --outdated option" and `plan_pip` treats that as "nothing found". `apply` upgrades only what the plan listed, so in that case it upgrades nothing via pip.
- Tests: `tests/test_farrier.py` (pytest, fake `ssh`) covers the refusal, drift, config, hypervisor, lock, opt-in, validation and rollback-hint paths; CI runs it on Python 3.12. The new apply path has not been run against a real host.
- SSH only, key auth: no agent, no daemon, no recurring scheduler. `apply` runs apt with a 90-minute SSH timeout, npm/pip with 15-minute timeouts.
- apt is the contract; npm and pip are opt-in and best-effort. A failing npm or pip step is reported ("npm skipped …"), never fatal to the apt result.
- Physical hosts cannot be snapshotted: no `vmid` means no rollback, only the before/after report.
- The "one job at a time" lock is local to the machine running `farrier` (`~/.cache/farrier/<target>.lock`): two machines patching the same box are not serialised.
- Hypervisor detection knows Proxmox only (`pveversion`, `/etc/pve`); mark other hypervisors `hypervisor: true`.
- Plan and apply share package lists (no second `apt-get update`), but something else refreshing the lists on the box in the seconds between the check and the upgrade (e.g. `apt-daily`) is not prevented.
- It patches packages, not configuration: it will not migrate a broken service or fix a bad rebase.

## Licence and credits

AGPL-3.0-or-later (see [LICENSE](LICENSE)). `farrier` is the standalone version of the patcher inside [warden](https://github.com/casareanderson/warden); sibling tools in the same family: [sieve](https://github.com/casareanderson/sieve) (known-vulnerability scan), [proctor](https://github.com/casareanderson/proctor) (PR review) and [ephor](https://github.com/casareanderson/ephor) (AI-agent exposure).
