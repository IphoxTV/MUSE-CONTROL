# Usage audit — lessons from field use

What real use on a Windows PC taught this project, condensed to the
systemic causes and the rules that prevent them. Local tests do not
replace proof on real hardware (DXGI, UI Automation, taskbar, WASAPI).

## Why things kept breaking: six structural causes

1. **Untyped contracts across three languages.** Page JavaScript, the
   Python server and the PowerShell UIA worker exchanged free-form
   dicts: a renamed field, an omitted key or a wrong type (bool/int,
   string/number) passed mocks and exploded on Windows. Fix:
   `src/muse_contract.py` is the single schema (actions, required
   fields/types, result keys, mandatory `verified`), validated
   fail-fast before locks, gates or effects, with a contract-version
   mismatch banner on the page.
2. **Mixin refactors with implicit signatures.** Splitting the agent
   into mixins hid method signatures from callers; ctypes prototypes
   set by one action were suffered by another. Fix: AST/inspect tests
   over every `self.*` call, prototypes declared once and called
   explicitly, and a single shared Win32 types module
   (`src/muse_win32_types.py`) — duplicate ctypes classes with identical
   layout are not interchangeable when `argtypes` are declared.
3. **Mocks that do not reproduce Windows.** Mocks accept any payload
   and have no mixed DPI, cloaked XAML, UIPI, foreground lock or UIA
   providers that revert on focus loss. Fix: Windows fixtures with fake
   user32/dwmapi/SendInput, a Windows simulation fixture, payload
   parsing with a real PowerShell parser, and the Windows self-test as
   the only judge of real-hardware behaviour (see
   [GATE-WINDOWS.md](GATE-WINDOWS.md)).
4. **Multiple caches without a single generation.** UIA worker cache,
   agent cache, page render signature, scan epoch and job records each
   had their own TTL, producing oscillation and resurrected "ghost"
   windows. Fix: one invalidation generation, singleflight scans,
   freshness TTL aligned with polling, render signatures without
   volatile fields, and complete vs. stale data kept separate and
   declared.
5. **Fragile UIA selectors.** Name/role do not identify a control:
   homonyms, changing RuntimeIds, generic Windows 11 classes, unnamed
   Custom elements, MSAA/UIA duplicates. First match meant the wrong
   field. Fix: composite identity (element id, handle, source, binding
   bounds), ambiguity refused with candidates, explicit selection, and
   value/focus verified after the action. Field discovery is targeted
   per window handle, independent of any stale global scan.
6. **Actions without end-to-end verification.** Window/focus calls
   returned declared success without checking the result. Fix:
   `verified` is mandatory in the contract for window, semantic and
   shell actions, checked with bounded polling; unconfirmed effects
   are errors, never invented successes.

Standing rule: every new action/field goes through the contract
(schema + dispatch test + page), every Windows action declares how it
verifies its effect, and every cache declares its generation/TTL and
who invalidates it. If one of those answers is missing, the change is
not finished.

## Further rules earned the hard way

- **Labels need a state machine.** Confirmation/countdown labels that
  resynchronise themselves freeze or go stale. Rendering is separate
  from sync, timers run in try/finally, and only one confirmation is
  active at a time.
- **Scan budgets are partitioned** across shell, windows and edit
  controls, with a deadline per surface; a sequential budget starves
  the surfaces that matter.
- **Counts come from one source** and are checked by contract
  invariants; raw and deduplicated counts are never silently corrected
  into each other.
- **Text-sending actions declare a single source**, its length and
  SHA-256; the server refuses mismatches before any effect. Sources
  are never mirrored, merged or coalesced.
- **Physical keyboard input needs a locked target** (handle + process
  + title), verified before and during every chunk, with zero-leak
  abort if the foreground changes. The browser, chat windows and the
  control page are never targets.
- **Embedded payloads are parsed by a real parser** in the gate; a
  syntax error in a generated PowerShell payload must fail locally,
  not on the target PC.
- **Direct is the primary path, not the HUD.** Monitor image →
  UIA/Win32 hit-test → UIA pattern or posted window message; typing
  targeted at the last direct click. `SendInput` is reserved for
  consented physical input. Start/dropdown pattern order and targeted
  subtree search are documented in
  [RESEARCH-DIRECT-SHELL-DROPDOWN.md](RESEARCH-DIRECT-SHELL-DROPDOWN.md).
- **Synthetic touch/pen is not used** on the shell: legacy promotion
  can move the user's cursor while the click still fails. See
  [RESEARCH-PEN-TOUCH-PROMOTION.md](RESEARCH-PEN-TOUCH-PROMOTION.md).

## Verified strengths

- Dual channel: visual (in-memory MJPEG stream, DXGI with declared GDI
  fallback) plus semantic (UI Automation patterns) plus command/macro.
- Whole-PC workspace with restrictions on critical system folders and
  the registry; reading allowed everywhere.
- Dynamically detected monitors with switching from the page, API or
  `F2`; installed-app catalog with identity-based deduplication.
- Cancellable jobs, clipboard, server-side crop, export with a real
  preview and no-overwrite confirmation.
- Loopback-only server, no free shell, delete rate limiting, and a
  persistent token with an HttpOnly/SameSite=Strict cookie (see
  [../SECURITY.md](../SECURITY.md)).

## Known limits

- Path policy and registry blocking are **heuristic, not a sandbox**:
  canonicalised device/UNC-admin paths and refusal of ADS/trailing/
  ambiguous forms, textual registry patterns (including decoded
  `-EncodedCommand`); hard links, post-check junctions, obfuscation and
  compiled binaries can evade them. ACLs/UAC remain the last defence.
- UIA/app deduplication is heuristic (name + position, shortcut
  targets): distinct controls can merge, or one control can duplicate
  when its name/position changes.
- The persistent token is a password on disk: whoever reads
  `runtime/token.txt` or the cookie can use the agent while it runs.
- Windows 11 Start/XAML menus can expose incomplete UIA controls;
  games, canvas and 3D editors have a poor semantic channel.
- UAC, exclusive fullscreen and protected content are out of reach.
- Search/snapshot over huge roots is truncated, with the truncation
  declared.
