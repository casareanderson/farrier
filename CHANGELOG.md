# Changelog

## Unreleased

- Apply checks protected packages in both the dry run and APT's transaction. It requires a readable config and a configured target, locks concurrent applies to each SSH hostname on the invoking account, and holds automatic reboots on Proxmox or an inconclusive probe.
- Plan uses the installed APT indexes and includes automatic removals.
