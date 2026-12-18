# Periodic pruning for one user

`agent-ram-gate prune` removes stale reservations and abandoned waiters. Use
one scheduler under the account that owns the state. Neither example needs
root. Both assume the default state directory, `~/.agent-ram-gate`.

## Check the command first

Run these in a terminal as that user:

```sh
command -v agent-ram-gate
agent-ram-gate status --json
agent-ram-gate prune --dry-run
```

The dry run checks the command without writing state. It does not list the
records that would be removed. Use the absolute executable path from the
first command in place of `/opt/gate/bin/agent-ram-gate` below. Schedulers
do not normally see your interactive shell's PATH or activated environment.

If your workers set `AGENT_RAM_GATE_DIR`, set the same absolute directory
in the service's `Environment=` or the agent's `EnvironmentVariables`.
Check that the job points to the intended state before enabling it.

## Linux with a systemd user timer

Save `~/.config/systemd/user/ram-gate-prune.service`:

```ini
[Unit]
Description=Prune stale RAM gate records

[Service]
Type=oneshot
ExecStart=/opt/gate/bin/agent-ram-gate prune --dry-run
```

Save `~/.config/systemd/user/ram-gate-prune.timer`:

```ini
[Unit]
Description=Check the RAM gate every 15 minutes

[Timer]
OnStartupSec=15min
OnUnitActiveSec=15min

[Install]
WantedBy=timers.target
```

Test the service once with the timer still disabled:

```sh
systemctl --user daemon-reload
systemctl --user start ram-gate-prune.service
journalctl --user -u ram-gate-prune.service -n 10
```

If the log shows the dry run succeeded, remove `--dry-run` from
`ExecStart`, run `systemctl --user daemon-reload` again, then run
`systemctl --user enable --now ram-gate-prune.timer`. Check the next run
with `systemctl --user list-timers ram-gate-prune.timer`. To stop scheduling,
run `systemctl --user disable --now ram-gate-prune.timer`.

## macOS with a user LaunchAgent

Save `~/Library/LaunchAgents/local.ram-gate-prune.plist`:

```xml
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key>
  <string>local.ram-gate-prune</string>
  <key>ProgramArguments</key>
  <array>
    <string>/opt/gate/bin/agent-ram-gate</string>
    <string>prune</string>
    <string>--dry-run</string>
  </array>
  <key>StartInterval</key>
  <integer>900</integer>
</dict>
</plist>
```

Load the dry-run agent in your login session, start it once, inspect its
last exit code after it finishes, then unload it:

```sh
job="$HOME/Library/LaunchAgents/local.ram-gate-prune.plist"
domain="gui/$(id -u)"
plutil -lint "$job"
launchctl bootstrap "$domain" "$job"
launchctl kickstart "$domain/local.ram-gate-prune"
launchctl print "$domain/local.ram-gate-prune"
launchctl bootout "$domain" "$job"
```

After a successful dry run (exit code 0), remove the entire
`<string>--dry-run</string>` line, check the plist with `plutil` again and
repeat the `bootstrap` command to schedule real pruning. To stop it, use
`bootout` and move the plist out of `~/Library/LaunchAgents` so it won't
load at your next login.
