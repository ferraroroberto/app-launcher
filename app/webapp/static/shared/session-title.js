// How a session is named: the one title both the Coding tab and the Board
// show, plus the project-folder helper it reads. Pure; no DOM.
import { state } from '../state.js';

// Last path segment of a session's project dir — the project folder name
// the row's context line shows in place of the full path.
export function projectFolder(s) {
  const dir = String((s && s.project_dir) || '');
  const parts = dir.split(/[\\/]/).filter(Boolean);
  return parts.length ? parts[parts.length - 1] : '';
}

// The folder name lowercased, used to spot a live title that merely echoes it.
function projectBasename(s) {
  return projectFolder(s).toLowerCase();
}

// Display title for a session, with smart precedence. The single source of truth both the Coding tab and the Board
// tab call, so a live session shows an identical title on both — do not
// re-derive a title in board.js or anywhere else.
//
//   0. ``manual_title`` — a launcher-native rename always wins.
//      It is the one title channel that works identically across every
//      agent (including detached sessions) without depending on agent-native
//      OSC support, so it overrides every auto-derived source below.
//   1. ``shared_name`` (joined agent-aware server-side into
//      every session dict as shared_name/shared_name_source) wins outright
//      when it's a real Claude-assigned title (name_source !== 'derived') —
//      the one cross-tab authoritative source: Claude's own /resume picker
//      title, kept fresh on every UserPromptSubmit/Stop hook fire.
//   2. else the OSC-parsed ``live_title`` — kept as a same-poll-cycle-faster
//      supplement: it updates sub-second inside an open terminal (parsed
//      straight off the PTY), while the shared source only refreshes on the
//      next hook fire + sessions-state.json poll. Only some agents self-name
//      per conversation this way: Claude emits a real summary, Codex emits
//      "<folder> | <model>", Pi emits "π - <folder>", Antigravity/Copilot
//      emit nothing — a short title that's just the folder name is a
//      project echo, no more distinctive than the launch name, so it's
//      skipped here in favor of prompt_title below.
//   3. else the first-prompt-derived title (prompt_title) — covers agents
//      that don't self-name, and de-genericizes the folder-only echoes.
//   4. else the shared name even when it's the generic derived
//      "<project>-N" fallback — still better than a bare project echo since
//      it distinguishes sibling sessions in the same directory.
//   5. else the folder-echo live title, then the launch name.
// A live title that is only a shell's path (Antigravity runs under cmd.exe and
// never retitles it, so the terminal keeps "C:\Windows\system32\cmd.EXE")
// names nothing, and every such lane would read the same. It is dropped, and
// the session is named by ``shellTitleFallback`` instead.
// Coding agents prefix their live title with a brand glyph (Claude's green ✳);
// the per-session agent icon already identifies the agent, so strip any
// leading run of non-alphanumeric characters.
export function sessionTitle(s) {
  const manual = String((s && s.manual_title) || '').trim();
  if (manual) return manual;
  const shared = String((s && s.shared_name) || '').trim();
  const sharedDerived = !!(s && s.shared_name_source === 'derived');
  const live = String((s && s.live_title) || '')
    .replace(/^[^\p{L}\p{N}]+/u, '')
    .trim();
  const prompt = String((s && s.prompt_title) || '').trim();
  if (SHELL_PATH_TITLE.test(live)) return shellTitleFallback(s, shared, sharedDerived, prompt);
  const base = projectBasename(s);
  // A short live title containing the folder name is a project echo (Codex /
  // Pi), no more distinctive than the launch name. A real summary is longer
  // and not folder-dominated, so the word-count guard lets it through.
  const projectEcho = !!live && !!base &&
    live.toLowerCase().includes(base) && live.split(/\s+/).length <= 4;
  if (shared && !sharedDerived) return shared;
  if (live && !projectEcho) return live;
  if (prompt) return prompt;
  if (shared) return shared;
  return live || (s && s.name) || (s && s.project) || 'session';
}

// A terminal title that is a shell executable, bare or with its directory:
// what a console shows when the program in it never sets a title.
const SHELL_PATH_TITLE = /^(?:.*[\\/])?(?:cmd|powershell|pwsh|bash|sh|zsh|wsl)(?:\.exe)?$/i;

// The name for a session whose live title is a bare shell path, after the
// manual rename has already been tried: the agent's own saved name, then the
// session's issue (``repo#N`` from its active-issue marker), then its first
// prompt, then the generic saved name, then "<Agent> · <repo>".
function shellTitleFallback(s, shared, sharedDerived, prompt) {
  if (shared && !sharedDerived) return shared;
  const issue = String((s && s.issue) || '').trim();
  if (issue) return issue;
  if (prompt) return prompt;
  if (shared) return shared;
  const repo = projectFolder(s) || (s && s.name) || (s && s.project) || '';
  const known = (state.agents || []).find(function (a) { return a.id === s.agent; });
  const agent = known ? known.label : String((s && s.agent) || '');
  return [agent, repo].filter(Boolean).join(' · ') || 'session';
}
