# Command/macro audit and redesign

Audit of the first command/macro implementation from the operator's
point of view (working through the browser page and its DOM, not an
abstract API), and the redesign that followed.

## What was wrong

Running one command from a clean monitor took four or more interactions
and an ambiguous read: the command row was buried in the compact HUD
workspace, invisible at rest, among roughly a hundred DOM controls, and
the outcome was a one-line human summary with truncated output. There
was no structured JSON in the DOM, so the operator had to interpret
prose or screenshots. Text syntax covered only a few verbs, in a
single-line input, with no JSON macros.

Defects found (causes, not symptoms):

- **Envelope treated as result.** The guarded dispatcher returns
  `{ok, action, result}`; the command layer used the envelope as the
  result. Write readback read an empty field, `matches_expected=False`,
  yet the command reported success because the check was
  `matches is not False`. False verification declared as success: the
  most serious defect.
- **Fake launch verification.** Any foreground window counted; nothing
  matched it to the launched app.
- **Unperformed write reported as ok.** An overwrite that required
  confirmation (nothing written) still returned success.
- **No dry-run**: no way to see the plan, app resolution or policy
  outcome before real effects.
- **No idempotency**: a retry (double click, network, repeated turn)
  re-executed writes, launches and scripts.
- **No undo**: backups existed underneath, but no token to undo from
  the same interface.
- **Poor errors in the page**: details, hints and candidates were lost;
  a wrong verb got no suggestion.
- **No autocomplete or templates**: syntax and exact app names had to
  be remembered.

## Redesign

- **Command bar outside the HUD**: an always-visible ⌘ button (or
  `Ctrl+K`) with a multi-line input (text or JSON command/macro) and
  Run / Simulate (dry-run) / Verbs / Close. Path: one click, one
  command, Enter. The HUD remains recovery-only, the direct monitor is
  unchanged, and typing in the bar never leaks into the monitor.
- **Structured JSON result in the DOM** (`#cmdResultJson`, aria-live
  summary, `data-state`/`data-verified`): the exact outcome is read
  from the DOM, never from a screenshot.
- **Autocomplete** (`suggest`): verbs, templates and installed apps
  from the query, as clickable debounced suggestions.
- **Templates**: read-only ones (installed apps, windows, status)
  execute; launch and write+read macro templates only fill the input.
- **Dry-run**: plan with the mapped action, target existence/type,
  protected-write policy, resolved app plus candidates, resolved
  window and declared effects, with `executed=false` and zero effects.
- **Idempotency**: `idempotency_key` on command/macro (macro steps get
  derived keys); replaying the same payload returns the cached result
  with `replayed=true`, the same key with a different payload is a
  structured 409 conflict, and errors are not cached. The page
  generates one key per unchanged input, so double clicks are safe.
- **Undo for writes**: write/replace return an `undo_token`;
  `undo <token>` restores the previous content or removes a created
  file, and refuses if the file changed since (declared conflict).
- **Honest verification**: the envelope is unwrapped once; write/
  replace use real readback and unperformed writes are `ok=false`;
  launch/open require a matching window (new or declared existing)
  within a bounded timeout, otherwise `verified=false` with a warning;
  run/script require return code 0; a macro is complete only if every
  step is ok.
- **Structured errors**: `{ok:false, error:{kind, message, status,
  details, hint}}`, unknown verbs get `did_you_mean`, ambiguous windows
  return candidates with a native-handle hint.
- **Complete text syntax**: `write <path> :: <text>`,
  `run <cmd> <path>`, `script <path>`, `focus <title>`,
  `suggest <query>`, `undo <token>` and direct JSON `{...}`.
- **Security unchanged**: closed verbs, no free shell, per-verb
  write/script/input gates declared in advance, system-folder and
  registry policy underneath, and the user's mouse/HUD never in the
  normal path.

## Verification

Simulation tests cover the full suggest → apps → launch → write → read
→ list → script → windows → focus → move scenario with the real
envelope; dry-run with zero effects; idempotency replay/conflict; undo
of creation/overwrite/conflict; unverified launch without a window;
errors and syntax; a real-agent macro with replay and dry-run; and the
command-bar UI outside the HUD with DOM JSON. Browser E2E covers the
bar from a closed HUD, a status command, DOM JSON, zero typing leak and
`Esc`.

Still to prove on a real Windows PC: the real app catalog, launch with
a matching window, file/script macros and an unchanged user cursor.
