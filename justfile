set shell := ["bash", "-euo", "pipefail", "-c"]
set windows-shell := ["powershell.exe", "-NoProfile", "-Command"]

py := if os_family() == "windows" { "python" } else { "python3" }
repo_cli := "tools/repo.py"

# List available harness verbs
default:
    @just --list

# Show concise git, catalog, and AI ledger orientation
status:
    {{py}} -B "{{repo_cli}}" status

# Run Go unit tests and static analysis
test:
    go test ./...
    go vet ./...

# Build standalone Windows binary (dist/UUDisplaySwitch.exe)
[windows]
build:
    powershell.exe -NoProfile -ExecutionPolicy Bypass -File scripts/build.ps1

# Run deterministic repository invariant checks
check:
    {{py}} -B "{{repo_cli}}" check

# Rebuild or incrementally refresh the local SQLite catalog
reindex *args:
    {{py}} -B "{{repo_cli}}" reindex {{args}}

# Search files, symbols, headings, manifests, and receipts
find query *args:
    {{py}} -B "{{repo_cli}}" find "{{query}}" {{args}}

# Remove ephemeral local work/ scratch artifacts cleanly
[windows]
clean-work:
    if (Test-Path -LiteralPath 'work') { Remove-Item -LiteralPath 'work' -Recurse -Force }

# Run a read-only SQLite query against .cache/catalog.sqlite
sql query:
    {{py}} -B "{{repo_cli}}" sql "{{query}}"
