# Security policy

The current 0.1.x line receives security fixes. Report suspected vulnerabilities
through the repository's private vulnerability reporting feature. If it is
unavailable, request a private reporting channel in a public issue without
including reproduction details.

Include the version, platform, impact and a minimal synthetic example. Remove
account identifiers, local paths, private labels and credentials. Avoid posting
raw state or shell histories.

## Trust boundary

- Use a private, local state directory writable only by the participating user.
  The gate trusts its configuration, clients and filesystem. A writer can
  alter estimates or release reservations. Slot IDs are identifiers, never
  authentication credentials.
- Keep the executable and its search path under your control. Review printed
  hook examples before merging. Hook input is ignored. Never interpolate tool
  arguments into the hook command.
- Only launch commands you trust. The child inherits the caller's permissions
  and environment. This scheduler provides no sandbox or security isolation.
- Use cgroups or Job Objects for hard resource boundaries. An admission
  decision cannot contain an untrusted program.
- An invalid state file stops admission. Stop all cooperating clients, inspect
  and back up the file, then move it aside before restarting. Never remove the
  lock or guard while clients are running.
