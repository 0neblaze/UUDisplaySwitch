<!-- ai-repo-blueprint: version=2.0.0 modules=base,software,sql-search mode=graft -->
# AGENTS.md — UUDisplaySwitch

Pure Go (`CGO_ENABLED=0`) + Win32 native API virtual display switcher for Windows 10/11 x64 (`module uudisplayswitch`, Tree 3A).

## 1. Repository Layout & Build Contract
- `cmd/uudisplayswitch/` — main Windows application package (`*_windows.go`, `*_test.go`, embedded `app.ico`, `app.manifest`).
- `internal/genrsrc/` — pure Go PE COFF `.syso` resource generator (icons + PerMonitorV2 DPI + ComCtl32 v6 manifest).
- `scripts/build.ps1` — runs `go test ./...`, `go vet ./...`, generates `cmd/uudisplayswitch/rsrc_windows_amd64.syso`, and compiles `dist/UUDisplaySwitch.exe`.
- `tests/windows/` — Windows runtime & memory verification scripts.
- `dist/` and `work/` — gitignored local build outputs and ephemeral scratch/probe files; run `just clean-work` to purge `work/`.

## 2. Verification & Governance Rules (U1–U5)
<!-- MODULE_RULES -->
- **OSS Root Tier:** Root Markdown files are limited to standard OSS docs (`README.md`, `AGENTS.md`, `THIRD_PARTY_NOTICES.md`, `CHANGELOG.md`, `CONTRIBUTING.md`, `SECURITY.md`, `LICENSE.md`); NEVER create `PLAN.md`, `TODO.md`, `AUDIT*.md`, `SUMMARY*.md`, `CLAUDE.md`, `GEMINI.md`, or `.log`.
- **U1 Sole AI Ledger:** Record AI engineering milestones only in `AI/README.md` (<=80 lines).
- **U3/U4 Hygiene:** Zero OS symlinks (`120000`), zero committed files >10 MB; Unix LF on `*.go`/`*.py`/`justfile`/`.ignore`/`.gitattributes`, CRLF on `*.ps1`.
- **U5 Search & Gate:** Run `just find "<q>"` before blind traversal; run `just test`, `just build`, and `just check` after code or layout edits.
