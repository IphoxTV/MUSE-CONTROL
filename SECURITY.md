# Security model

MUSE//CONTROL gives a local browser page control over the computer it
runs on: screen, mouse, keyboard, files and (when enabled) scripts.
Treat the session token like a password for the whole PC.

- The agent binds to loopback only (`127.0.0.1`) and validates Host and
  Origin. No port is opened to the LAN or the internet.
- Every API action requires authentication; mutating POSTs also require
  a custom action header.
- Input, write, scripts and clipboard are separate opt-in flags.
  `START.bat` enables all of them for convenience and arms physical
  mouse/keyboard input from startup, with no expiry, until the user
  disarms it on the page or closes the agent. Do not use it on a
  machine or account you do not fully control.
- Physical input can be requested by the assistant but only approved,
  armed or disarmed by the user. When a target window is locked, input
  stops if the foreground window changes.
- There is no free shell: discrete actions and closed project commands
  only.
- Reading is allowed across the PC. Writing, deleting and moving are
  blocked in critical Windows system folders (including through
  symlinks and canonicalised device/UNC-admin paths), and
  registry-modifying scripts are blocked when detected. Both checks are
  heuristic, not a sandbox: hard links, junctions created after the
  check, arbitrary obfuscation and compiled binaries can evade them.
  Windows ACLs and UAC remain the last line of defence.
- Child processes do not inherit the agent token environment variable.
- Delete commands are rate-limited; a burst locks the agent until it is
  restarted.
- Screen frames exist only in memory and are never saved to disk. The
  local audit log (`runtime/audit.jsonl`) records actions, not typed
  text (only its length).
- UAC/secure-desktop prompts are intentionally out of reach. The agent
  runs with the permissions of the user who started it.

Known limits: the bootstrap URL and session cookie currently carry the
persistent token, so keep browser history, console output and the
`runtime/` folder private. Do not put the project folder in a synced or
shared directory while `runtime/token.txt` exists. Rotate the token by
stopping the agent, deleting `runtime/token.txt`, and restarting.

Please report security issues privately to the maintainer instead of
opening a public issue with exploit details.
