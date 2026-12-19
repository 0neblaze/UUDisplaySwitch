#!/usr/bin/env python3
"""Self-contained SQLite FTS5/B-Tree polyglot catalog, DuckDB bridge, and repo invariant checker.

Pure Python 3.10+ standard library. Single-writer on primary host (journal_mode=DELETE);
use --readonly on WSL2 (/mnt/c) to open with SQLite URI mode=ro&immutable=1.
"""
from __future__ import annotations

import argparse
import fnmatch
import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import quote

try:
    import tomllib  # Python 3.11+
except ImportError:  # pragma: no cover
    tomllib = None  # type: ignore[assignment]

SCHEMA_VERSION = "2.0.0"
MAX_BLOB_BYTES = 10 * 1024 * 1024
MAX_FTS_BYTES = 32 * 1024
SKIP_DIRS = {
    ".git",
    ".cache",
    ".venv",
    ".pixi",
    ".lake",
    "target",
    "build",
    "dist",
    "out",
    "node_modules",
    "__pycache__",
    ".next",
    ".nuxt",
    ".wrangler",
    ".turbo",
    "DerivedData",
    ".build",
    "Pods",
    ".gradle",
    "coverage",
    ".ruff_cache",
    ".pytest_cache",
    "vendor",
}
TEXT_EXTS = {
    ".py", ".rs", ".go", ".cs", ".c", ".cc", ".cpp", ".h", ".hpp",
    ".js", ".jsx", ".mjs", ".cjs", ".ts", ".tsx",
    ".r", ".rmd", ".tex", ".bib", ".lean",
    ".md", ".mdx", ".txt", ".yaml", ".yml", ".toml", ".json", ".jsonl",
    ".sh", ".bash", ".zsh", ".ps1", ".psm1", ".cmd", ".bat",
    ".css", ".scss", ".html", ".xml", ".sql", ".csv", ".tsv",
    ".ini", ".cfg", ".cmake", ".mk", ".conf",
}
HEADER_RE = re.compile(
    r"^<!--\s*(ai-repo-blueprint|research-repo-template):\s*(.+?)\s*-->"
)
STRAY_MD_RE = re.compile(
    r"(?:^|[_\-\s])(ai|plan|audit|scratch|scratchpad|summary|todo)(?:$|[_\-\s\d.])"
    r"|^(claude|gemini|index)\.md$",
    re.IGNORECASE,
)
UPPER_STRAY_RE = re.compile(r"(AI|PLAN|AUDIT|SCRATCH|SUMMARY|TODO)")
README_LANG_RE = re.compile(r"^README\.[A-Za-z0-9_-]+\.md$")
OSS_ROOT_MD = {
    "README.md",
    "AGENTS.md",
    "CHANGELOG.md",
    "CONTRIBUTING.md",
    "SECURITY.md",
    "LICENSE.md",
    "THIRD_PARTY_NOTICES.md",
}
STRICT_ROOT_MD = {"README.md", "AGENTS.md"}
OSS_ARCHETYPES = {"software", "agent-skills"}
SECRET_GUARD_MODULES = {
    "secret-guard",
    "machine-ops",
    "vps-ops",
    "harness-ops",
    "android-audit",
    "personal-agent",
}
SECRET_FILE_GLOBS = (
    "*_ed25519*",
    "*.key",
    "*.pem",
    "*.p12",
    ".env",
    ".env.*",
    "*.private.json",
    "*密码*",
)
SECRET_ENV_ALLOW = {".env.example", ".env.sample", ".env.template"}

TEX_ENV_RE = re.compile(
    r"\\begin\{(theorem|lemma|proposition|corollary|definition)\}(?:\[([^\]]+)\])?"
)
TEX_LABEL_RE = re.compile(r"\\label\{([^}]+)\}")
LEAN_DECL_RE = re.compile(
    r"^\s*(?:private\s+|protected\s+)?(theorem|lemma|def|structure|inductive)\s+([A-Za-z0-9_'.]+)"
)
PY_DECL_RE = re.compile(r"^\s*(?:async\s+)?(def|class)\s+([A-Za-z_][A-Za-z0-9_]*)")
RS_DECL_RE = re.compile(
    r"^\s*(?:pub(?:\([^)]*\))?\s+)?(?:async\s+)?(fn|struct|enum|trait)\s+([A-Za-z_][A-Za-z0-9_]*)"
)
GO_FUNC_RE = re.compile(r"^func\s+(?:\([^)]*\)\s+)?([A-Za-z_][A-Za-z0-9_]*)\s*\(")
GO_TYPE_RE = re.compile(r"^type\s+([A-Za-z_][A-Za-z0-9_]*)\s+(struct|interface)\b")
CS_TYPE_RE = re.compile(
    r"^\s*(?:(?:public|private|protected|internal|static|sealed|abstract|partial|readonly)\s+)*"
    r"(class|struct|interface|record|enum)\s+([A-Za-z_][A-Za-z0-9_]*)"
)
CS_METHOD_RE = re.compile(
    r"^\s*(?:(?:public|private|protected|internal|static|virtual|override|async|sealed|extern|unsafe|new)\s+)+"
    r"[A-Za-z_][A-Za-z0-9_<>,\[\]\?\. ]*\s+([A-Za-z_][A-Za-z0-9_]*)\s*\("
)
JSTS_DECL_RE = re.compile(
    r"^\s*(?:export\s+(?:default\s+)?)?(?:declare\s+)?(?:async\s+)?"
    r"(function|class|interface|type|enum)\s+([A-Za-z_$][A-Za-z0-9_$]*)"
)
JSTS_ARROW_RE = re.compile(
    r"^\s*(?:export\s+)?(?:const|let)\s+([A-Za-z_$][A-Za-z0-9_$]*)\s*=\s*(?:async\s*)?(?:\([^)]*\)|[A-Za-z_$][A-Za-z0-9_$]*)\s*=>"
)
R_FUNC_RE = re.compile(r"^\s*([A-Za-z_.][A-Za-z0-9_.]*)\s*(?:<-|=)\s*function\s*\(")
PS_FUNC_RE = re.compile(r"^\s*(?:function|filter)\s+([A-Za-z_][A-Za-z0-9_-]*)", re.IGNORECASE)
SH_FUNC_RE = re.compile(r"^\s*(?:function\s+([A-Za-z_][A-Za-z0-9_-]*)|([A-Za-z_][A-Za-z0-9_-]*)\s*\(\)\s*\{)")
CPP_TYPE_RE = re.compile(r"^\s*(?:template\s*<[^>]*>\s*)?(class|struct)\s+([A-Za-z_][A-Za-z0-9_]*)")
CPP_FN_RE = re.compile(
    r"^(?:[A-Za-z_][A-Za-z0-9_:<>*&\s]+?)\s+([A-Za-z_][A-Za-z0-9_:~]*)\s*\([^;]*\)\s*(?:const\s*)?(?:noexcept\s*)?\{"
)
MD_HEADING_RE = re.compile(r"^(#{1,3})\s+(.+?)\s*$")
BIB_ENTRY_RE = re.compile(r"@([A-Za-z]+)\s*\{\s*([^,\s]+)\s*,")
BIB_FIELD_RE = re.compile(r"^\s*([A-Za-z]+)\s*=\s*[\{\"](.+?)[\}\"],?\s*$")
JUST_RECIPE_RE = re.compile(r"^([A-Za-z_][A-Za-z0-9_-]*)(?:\s+[^:=]*)?:(?!=)")
MAKE_TARGET_RE = re.compile(r"^([A-Za-z0-9_.-]+)\s*:(?!=)")


def repo_root() -> Path:
    here = Path(__file__).resolve().parent
    for cand in (here, *here.parents):
        if (cand / "AGENTS.md").is_file():
            return cand
    for cand in (here, *here.parents):
        if (cand / ".git").exists():
            return cand
    return here.parent if here.name == "tools" else Path.cwd().resolve()


def parse_agents_header(root: Path) -> dict[str, object]:
    info: dict[str, object] = {
        "brand": None,
        "version": None,
        "modules": set(),
        "mode": "init",
        "ai": "required",
    }
    agents = root / "AGENTS.md"
    if not agents.is_file():
        return info
    lines = agents.read_text(encoding="utf-8", errors="replace").splitlines()
    if not lines:
        return info
    m = HEADER_RE.match(lines[0].strip())
    if not m:
        return info
    info["brand"] = m.group(1)
    for tok in m.group(2).split():
        if "=" not in tok:
            continue
        k, v = tok.split("=", 1)
        k = k.strip().lower()
        v = v.strip()
        if k == "version":
            info["version"] = v
        elif k == "modules":
            info["modules"] = {x.strip() for x in v.split(",") if x.strip() and x.strip() != "base"}
        elif k == "mode" and v in {"init", "graft"}:
            info["mode"] = v
        elif k == "ai" and v in {"required", "optional"}:
            info["ai"] = v
    return info


def is_lf_enforced(fp: Path) -> bool:
    name = fp.name
    ext = fp.suffix.lower()
    return (
        ext in {".sh", ".bash", ".zsh", ".py"}
        or name in {"justfile", "Makefile", "GNUmakefile", ".ignore", ".gitattributes"}
    )


def is_secret_path(rel: str) -> bool:
    parts = rel.split("/")
    if "private" in parts[:-1]:
        return True
    for i in range(len(parts) - 2):
        if parts[i] == "secrets" and parts[i + 1] == "local":
            return True
    name = parts[-1]
    if name in SECRET_ENV_ALLOW:
        return False
    low = name.lower()
    for pat in SECRET_FILE_GLOBS:
        if fnmatch.fnmatch(low, pat.lower()) or fnmatch.fnmatch(name, pat):
            return True
    return False


def rel_posix(path: Path, root: Path) -> str:
    return path.relative_to(root).as_posix()


def run_git(root: Path, args: list[str]) -> tuple[int, str]:
    if not (root / ".git").exists():
        return 1, ""
    try:
        proc = subprocess.run(
            ["git", "-c", "core.quotepath=false", *args],
            cwd=root,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=10,
        )
        return proc.returncode, proc.stdout
    except (OSError, subprocess.SubprocessError):
        return 1, ""


def git_blob_map(root: Path) -> dict[str, str]:
    rc, out = run_git(root, ["ls-files", "-s"])
    if rc != 0:
        return {}
    mapping: dict[str, str] = {}
    for line in out.splitlines():
        parts = line.split("\t", 1)
        if len(parts) == 2:
            meta = parts[0].split()
            if len(meta) >= 2:
                mapping[parts[1]] = meta[1]
    return mapping


def git_ignored_set(root: Path, paths: list[str]) -> set[str]:
    if not paths or not (root / ".git").exists():
        return set()
    try:
        proc = subprocess.run(
            ["git", "-c", "core.quotepath=false", "check-ignore", "-z", "--stdin"],
            cwd=root,
            input=b"\0".join(p.encode("utf-8") for p in paths),
            capture_output=True,
            timeout=10,
        )
        return {
            chunk.decode("utf-8", errors="replace")
            for chunk in proc.stdout.split(b"\0")
            if chunk
        }
    except (OSError, subprocess.SubprocessError):
        return set()


def classify_file(rel: str) -> tuple[str, str]:
    scope = (
        "result"
        if rel.startswith(("data/results/", "results/", "exchange/outputs/", "exchange/receipts/", "outputs/"))
        else "repo"
    )
    if rel.startswith("AI/"):
        return scope, "ai"
    p = Path(rel)
    if p.name in {"justfile", "Makefile", "GNUmakefile"}:
        return scope, "code"
    ext = p.suffix.lower()
    if ext in {".tex", ".bib"}:
        return scope, "tex"
    if ext == ".lean":
        return scope, "lean"
    if ext in {
        ".py", ".rs", ".go", ".cs", ".c", ".cc", ".cpp", ".h", ".hpp",
        ".js", ".jsx", ".mjs", ".cjs", ".ts", ".tsx",
        ".r", ".sh", ".bash", ".zsh", ".ps1", ".psm1", ".cmd", ".bat", ".mk",
    }:
        return scope, "code"
    if ext in {".yaml", ".yml", ".toml", ".json", ".ini", ".cfg", ".conf", ".xml"}:
        return scope, "config"
    if ext in {".md", ".mdx", ".rmd", ".txt"}:
        return scope, "doc"
    return scope, "data"


def walk_repo_files(root: Path, include_external: bool = False) -> list[Path]:
    external_dirs = {"data/external", "exchange/inputs/external", "data/raw"}
    found: list[Path] = []
    for dirpath, dirnames, filenames in os.walk(root):
        rel_dir = Path(dirpath).relative_to(root).as_posix()
        dirnames[:] = sorted(
            d for d in dirnames
            if d not in SKIP_DIRS
            and (include_external or f"{rel_dir}/{d}".lstrip("./") not in external_dirs)
        )
        for fn in sorted(filenames):
            found.append(Path(dirpath) / fn)
    return found


def open_db(db_path: Path, readonly: bool = False, immutable: bool = False) -> sqlite3.Connection:
    if readonly:
        encoded = quote(db_path.resolve().as_posix(), safe="/:")
        flags = "mode=ro&immutable=1" if immutable else "mode=ro"
        uri = f"file:{encoded}?{flags}"
        conn = sqlite3.connect(uri, uri=True, timeout=3.0)
    else:
        db_path.parent.mkdir(parents=True, exist_ok=True)
        if sys.platform == "darwin":
            try:
                (db_path.parent / ".metadata_never_index").touch(exist_ok=True)
            except OSError:
                pass
        conn = sqlite3.connect(str(db_path), timeout=3.0, isolation_level=None)
        conn.execute("PRAGMA journal_mode=DELETE;")
        conn.execute("PRAGMA busy_timeout=3000;")
        conn.execute("PRAGMA foreign_keys=ON;")
    conn.row_factory = sqlite3.Row
    return conn


def init_schema(conn: sqlite3.Connection) -> None:
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS meta (
            key TEXT PRIMARY KEY,
            value TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS files (
            path TEXT PRIMARY KEY,
            git_blob_sha TEXT,
            scope TEXT NOT NULL,
            kind TEXT NOT NULL,
            bytes INTEGER NOT NULL,
            mtime_ns INTEGER NOT NULL,
            lines INTEGER
        );
        CREATE TABLE IF NOT EXISTS symbols (
            id INTEGER PRIMARY KEY,
            file_path TEXT NOT NULL REFERENCES files(path) ON DELETE CASCADE,
            line INTEGER NOT NULL,
            kind TEXT NOT NULL,
            name TEXT NOT NULL,
            signature TEXT,
            status TEXT
        );
        CREATE INDEX IF NOT EXISTS idx_symbols_name ON symbols(name);
        CREATE INDEX IF NOT EXISTS idx_symbols_kind ON symbols(kind);
        CREATE TABLE IF NOT EXISTS citations (
            bib_key TEXT PRIMARY KEY,
            file_path TEXT NOT NULL,
            line INTEGER NOT NULL,
            year INTEGER,
            authors TEXT,
            title TEXT,
            doi TEXT
        );
        CREATE TABLE IF NOT EXISTS manifests (
            asset_id TEXT PRIMARY KEY,
            source_kind TEXT NOT NULL,
            file_path TEXT NOT NULL,
            sha256 TEXT,
            uri_or_doi TEXT,
            export_policy TEXT,
            local_path TEXT
        );
        CREATE TABLE IF NOT EXISTS experiments (
            run_id TEXT PRIMARY KEY,
            file_path TEXT NOT NULL,
            config_sha256 TEXT,
            receipt_sha256 TEXT,
            status TEXT,
            parquet_path TEXT,
            metrics_json TEXT NOT NULL
        );
        CREATE VIRTUAL TABLE IF NOT EXISTS fts_catalog USING fts5(
            entity_type,
            entity_id,
            file_path,
            title,
            body,
            tokenize='trigram'
        );
        """
    )


def _extract_md_headings(lines: list[str]) -> list[tuple[int, str, str, str, str | None]]:
    out: list[tuple[int, str, str, str, str | None]] = []
    in_fence = False
    for i, ln in enumerate(lines, 1):
        if ln.lstrip().startswith("```"):
            in_fence = not in_fence
            continue
        if not in_fence:
            m = MD_HEADING_RE.match(ln)
            if m:
                out.append((i, "heading", m.group(2).strip()[:100], ln.strip()[:120], None))
    return out


def extract_symbols(rel: str, text: str) -> list[tuple[int, str, str, str, str | None]]:
    p = Path(rel)
    ext = p.suffix.lower()
    lines = text.splitlines()
    out: list[tuple[int, str, str, str, str | None]] = []
    if p.name == "justfile":
        for i, ln in enumerate(lines, 1):
            if ln.startswith((" ", "\t", "#", "set ")):
                continue
            m = JUST_RECIPE_RE.match(ln)
            if m:
                out.append((i, "recipe", m.group(1), ln.strip()[:120], None))
        return out
    if p.name in {"Makefile", "GNUmakefile"} or ext == ".mk":
        for i, ln in enumerate(lines, 1):
            if ln.startswith((" ", "\t", "#", ".")):
                continue
            m = MAKE_TARGET_RE.match(ln)
            if m:
                out.append((i, "target", m.group(1), ln.strip()[:120], None))
        return out
    if ext in {".md", ".mdx"}:
        return _extract_md_headings(lines)
    if ext == ".rmd":
        out.extend(_extract_md_headings(lines))
        for i, ln in enumerate(lines, 1):
            m = R_FUNC_RE.match(ln)
            if m:
                out.append((i, "fn", m.group(1), ln.strip()[:120], None))
        return out
    if ext == ".r":
        for i, ln in enumerate(lines, 1):
            m = R_FUNC_RE.match(ln)
            if m:
                out.append((i, "fn", m.group(1), ln.strip()[:120], None))
        return out
    if ext == ".tex":
        for i, ln in enumerate(lines, 1):
            m = TEX_ENV_RE.search(ln)
            if m:
                name = (m.group(2) or f"{m.group(1)}@L{i}").strip()
                out.append((i, "tex_theorem", name, ln.strip()[:120], None))
            for lm in TEX_LABEL_RE.finditer(ln):
                out.append((i, "tex_label", lm.group(1).strip(), ln.strip()[:120], None))
    elif ext == ".lean":
        decls: list[tuple[int, str, str]] = []
        for i, ln in enumerate(lines, 1):
            m = LEAN_DECL_RE.match(ln)
            if m:
                decls.append((i, m.group(2), ln.strip()[:120]))
        for idx, (lineno, name, sig) in enumerate(decls):
            end = decls[idx + 1][0] - 1 if idx + 1 < len(decls) else len(lines)
            block = "\n".join(lines[lineno - 1 : end])
            status = "sorry" if re.search(r"\bsorry\b", block) else "verified"
            out.append((lineno, "lean_decl", name, sig, status))
    elif ext == ".py":
        for i, ln in enumerate(lines, 1):
            m = PY_DECL_RE.match(ln)
            if m:
                kind = "class" if m.group(1) == "class" else "fn"
                out.append((i, kind, m.group(2), ln.strip()[:120], None))
    elif ext == ".rs":
        for i, ln in enumerate(lines, 1):
            m = RS_DECL_RE.match(ln)
            if m:
                out.append((i, m.group(1), m.group(2), ln.strip()[:120], None))
    elif ext == ".go":
        for i, ln in enumerate(lines, 1):
            mf = GO_FUNC_RE.match(ln)
            if mf:
                out.append((i, "fn", mf.group(1), ln.strip()[:120], None))
                continue
            mt = GO_TYPE_RE.match(ln)
            if mt:
                out.append((i, mt.group(2), mt.group(1), ln.strip()[:120], None))
    elif ext == ".cs":
        for i, ln in enumerate(lines, 1):
            mt = CS_TYPE_RE.match(ln)
            if mt:
                out.append((i, mt.group(1), mt.group(2), ln.strip()[:120], None))
                continue
            mm = CS_METHOD_RE.match(ln)
            if mm and mm.group(1) not in {"if", "for", "while", "switch", "catch", "using", "lock"}:
                out.append((i, "fn", mm.group(1), ln.strip()[:120], None))
    elif ext in {".js", ".jsx", ".mjs", ".cjs", ".ts", ".tsx"}:
        for i, ln in enumerate(lines, 1):
            md = JSTS_DECL_RE.match(ln)
            if md:
                kind = "fn" if md.group(1) == "function" else md.group(1)
                out.append((i, kind, md.group(2), ln.strip()[:120], None))
                continue
            ma = JSTS_ARROW_RE.match(ln)
            if ma:
                out.append((i, "fn", ma.group(1), ln.strip()[:120], None))
    elif ext in {".ps1", ".psm1"}:
        for i, ln in enumerate(lines, 1):
            m = PS_FUNC_RE.match(ln)
            if m:
                out.append((i, "fn", m.group(1), ln.strip()[:120], None))
    elif ext in {".sh", ".bash", ".zsh"}:
        for i, ln in enumerate(lines, 1):
            m = SH_FUNC_RE.match(ln)
            if m:
                name = m.group(1) or m.group(2)
                if name:
                    out.append((i, "fn", name, ln.strip()[:120], None))
    elif ext in {".c", ".cc", ".cpp", ".h", ".hpp"}:
        for i, ln in enumerate(lines, 1):
            mt = CPP_TYPE_RE.match(ln)
            if mt:
                out.append((i, mt.group(1), mt.group(2), ln.strip()[:120], None))
                continue
            mf = CPP_FN_RE.match(ln)
            if mf and mf.group(1) not in {"if", "for", "while", "switch", "catch"}:
                out.append((i, "fn", mf.group(1), ln.strip()[:120], None))
    return out


def extract_citations(rel: str, text: str) -> list[tuple[str, str, int, int | None, str, str, str]]:
    out: list[tuple[str, str, int, int | None, str, str, str]] = []
    cur_key: str | None = None
    cur_line = 0
    fields: dict[str, str] = {}

    def flush() -> None:
        if cur_key:
            yr = int(fields["year"]) if fields.get("year", "").isdigit() else None
            out.append((
                cur_key, rel, cur_line, yr,
                fields.get("author", "")[:160],
                fields.get("title", "")[:200],
                fields.get("doi", "")[:120],
            ))

    for i, ln in enumerate(text.splitlines(), 1):
        m = BIB_ENTRY_RE.search(ln)
        if m:
            flush()
            cur_key = m.group(2).strip()
            cur_line = i
            fields = {}
            continue
        if cur_key:
            fm = BIB_FIELD_RE.match(ln)
            if fm:
                fields[fm.group(1).lower()] = fm.group(2).strip()
    flush()
    return out


def extract_manifest_yaml(rel: str, text: str) -> list[tuple[str, str, str, str, str, str, str]]:
    items: list[dict[str, str]] = []
    cur: dict[str, str] | None = None
    in_datasets = False
    for raw in text.splitlines():
        line = raw.split("#", 1)[0].rstrip()
        if not line.strip():
            continue
        if re.match(r"^datasets\s*:", line):
            in_datasets = True
            continue
        if in_datasets and not line.startswith((" ", "\t", "-")):
            in_datasets = False
        if not in_datasets:
            continue
        stripped = line.lstrip()
        if stripped.startswith("- "):
            if cur:
                items.append(cur)
            cur = {}
            rest = stripped[2:].strip()
            if ":" in rest:
                k, v = rest.split(":", 1)
                cur[k.strip()] = v.strip().strip("'\"")
        elif cur is not None and ":" in stripped:
            k, v = stripped.split(":", 1)
            cur[k.strip()] = v.strip().strip("'\"")
    if cur:
        items.append(cur)
    rows = []
    for idx, it in enumerate(items, 1):
        aid = it.get("id") or it.get("name") or f"dataset-{idx}"
        rows.append((
            aid, "shared_dataset", rel,
            it.get("sha256", ""),
            it.get("doi") or it.get("url") or it.get("uri", ""),
            it.get("export_mode") or it.get("export_policy", ""),
            it.get("local_path", ""),
        ))
    return rows


def extract_kernels_toml(rel: str, text: str) -> list[tuple[str, str, str, str, str, str, str]]:
    rows = []
    entries: list[dict[str, object]] = []
    if tomllib is not None:
        try:
            data = tomllib.loads(text)
            for key in ("kernel", "kernels"):
                val = data.get(key)
                if isinstance(val, list):
                    entries.extend(x for x in val if isinstance(x, dict))
        except Exception:
            entries = []
    else:
        cur: dict[str, object] | None = None
        for ln in text.splitlines():
            s = ln.strip()
            if s.startswith("[[kernel"):
                if cur:
                    entries.append(cur)
                cur = {}
            elif cur is not None and "=" in s and not s.startswith("#"):
                k, v = s.split("=", 1)
                cur[k.strip()] = v.strip().strip("'\"")
        if cur:
            entries.append(cur)
    for idx, k in enumerate(entries, 1):
        kid = str(k.get("id") or f"kernel-{idx}")
        rows.append((
            kid, "kernel_decision", rel,
            str(k.get("verify_receipt", "")),
            str(k.get("license", "")),
            str(k.get("status", "")),
            str(k.get("bench_receipt", "")),
        ))
    return rows


def do_reindex(root: Path, full: bool = False) -> tuple[int, int, int, int, float]:
    t0 = time.perf_counter()
    db_path = root / ".cache" / "catalog.sqlite"
    if full and db_path.exists():
        db_path.unlink()
    conn = open_db(db_path, readonly=False)
    try:
        init_schema(conn)
        existing = {
            r["path"]: (r["mtime_ns"], r["bytes"], r["git_blob_sha"])
            for r in conn.execute("SELECT path, mtime_ns, bytes, git_blob_sha FROM files")
        }
        blobs = git_blob_map(root)
        disk_files = walk_repo_files(root)
        ignored = git_ignored_set(root, [rel_posix(p, root) for p in disk_files])
        seen: set[str] = set()
        updated = 0
        conn.execute("BEGIN IMMEDIATE")
        for fp in disk_files:
            if fp.is_symlink():
                continue
            rel = rel_posix(fp, root)
            if rel in ignored or is_secret_path(rel):
                continue
            seen.add(rel)
            st = fp.stat()
            blob = blobs.get(rel)
            prev = existing.get(rel)
            if not full and prev == (st.st_mtime_ns, st.st_size, blob):
                continue
            updated += 1
            scope, kind = classify_file(rel)
            is_text = fp.suffix.lower() in TEXT_EXTS or fp.name in {"justfile", "Makefile", "GNUmakefile", "LICENSE"}
            text = ""
            nlines: int | None = None
            if is_text and st.st_size <= MAX_BLOB_BYTES:
                try:
                    raw = fp.read_bytes()
                    if b"\x00" not in raw[:2048]:
                        text = raw.decode("utf-8", errors="replace")
                        nlines = text.count("\n") + (1 if text and not text.endswith("\n") else 0)
                except OSError:
                    text = ""
            conn.execute("DELETE FROM fts_catalog WHERE file_path = ?", (rel,))
            conn.execute("DELETE FROM symbols WHERE file_path = ?", (rel,))
            conn.execute("DELETE FROM citations WHERE file_path = ?", (rel,))
            conn.execute("DELETE FROM manifests WHERE file_path = ?", (rel,))
            conn.execute("DELETE FROM experiments WHERE file_path = ?", (rel,))
            conn.execute(
                """INSERT OR REPLACE INTO files
                   (path, git_blob_sha, scope, kind, bytes, mtime_ns, lines)
                   VALUES (?, ?, ?, ?, ?, ?, ?)""",
                (rel, blob, scope, kind, st.st_size, st.st_mtime_ns, nlines),
            )
            conn.execute(
                "INSERT INTO fts_catalog (entity_type, entity_id, file_path, title, body) VALUES (?, ?, ?, ?, ?)",
                ("file", rel, rel, fp.name, text[:MAX_FTS_BYTES]),
            )
            if not text:
                continue
            for lineno, skind, name, sig, status in extract_symbols(rel, text):
                conn.execute(
                    "INSERT INTO symbols (file_path, line, kind, name, signature, status) VALUES (?, ?, ?, ?, ?, ?)",
                    (rel, lineno, skind, name, sig, status),
                )
                conn.execute(
                    "INSERT INTO fts_catalog (entity_type, entity_id, file_path, title, body) VALUES (?, ?, ?, ?, ?)",
                    ("symbol", f"{name}@{lineno}", rel, name, f"{skind} {sig} {status or ''}"),
                )
            if rel.endswith(".bib"):
                for c in extract_citations(rel, text):
                    conn.execute(
                        "INSERT OR REPLACE INTO citations (bib_key, file_path, line, year, authors, title, doi) VALUES (?, ?, ?, ?, ?, ?, ?)",
                        c,
                    )
                    conn.execute(
                        "INSERT INTO fts_catalog (entity_type, entity_id, file_path, title, body) VALUES (?, ?, ?, ?, ?)",
                        ("citation", c[0], rel, c[5], f"{c[0]} {c[4]} {c[3] or ''} {c[6]}"),
                    )
            if rel in {"data/manifest.yaml", "exchange/inputs/manifest.yaml"}:
                for mrow in extract_manifest_yaml(rel, text):
                    conn.execute(
                        "INSERT OR REPLACE INTO manifests (asset_id, source_kind, file_path, sha256, uri_or_doi, export_policy, local_path) VALUES (?, ?, ?, ?, ?, ?, ?)",
                        mrow,
                    )
                    conn.execute(
                        "INSERT INTO fts_catalog (entity_type, entity_id, file_path, title, body) VALUES (?, ?, ?, ?, ?)",
                        ("manifest", mrow[0], rel, mrow[0], " ".join(mrow[1:])),
                    )
            if rel in {"exchange/inputs/params.yaml", "data/params.yaml"}:
                conn.execute(
                    "INSERT OR REPLACE INTO manifests (asset_id, source_kind, file_path, sha256, uri_or_doi, export_policy, local_path) VALUES (?, ?, ?, ?, ?, ?, ?)",
                    ("params", "sweep_params", rel, "", "", "repo", rel),
                )
                conn.execute(
                    "INSERT INTO fts_catalog (entity_type, entity_id, file_path, title, body) VALUES (?, ?, ?, ?, ?)",
                    ("manifest", "params", rel, "params.yaml", text[:4096]),
                )
            if rel in {"code/kernels.toml", "linux/kernels/kernels.toml"}:
                krows = extract_kernels_toml(rel, text)
                if not krows:
                    krows = [("kernels", "kernel_registry", rel, "", "", "empty", rel)]
                for krow in krows:
                    conn.execute(
                        "INSERT OR REPLACE INTO manifests (asset_id, source_kind, file_path, sha256, uri_or_doi, export_policy, local_path) VALUES (?, ?, ?, ?, ?, ?, ?)",
                        krow,
                    )
                    conn.execute(
                        "INSERT INTO fts_catalog (entity_type, entity_id, file_path, title, body) VALUES (?, ?, ?, ?, ?)",
                        ("manifest", krow[0], rel, krow[0], " ".join(krow[1:])),
                    )
            if (
                rel.startswith(("data/results/", "results/", "exchange/receipts/", "outputs/"))
                and fp.name.startswith("receipt")
                and fp.suffix == ".json"
            ):
                try:
                    rec = json.loads(text)
                    if isinstance(rec, dict):
                        rid = str(rec.get("run_id") or fp.stem)
                        conn.execute(
                            "INSERT OR REPLACE INTO experiments (run_id, file_path, config_sha256, receipt_sha256, status, parquet_path, metrics_json) VALUES (?, ?, ?, ?, ?, ?, ?)",
                            (
                                rid, rel,
                                str(rec.get("config_sha256", "")),
                                str(rec.get("receipt_sha256", "")),
                                str(rec.get("status", "unknown")),
                                str(rec.get("parquet_path", "")),
                                json.dumps(rec.get("metrics", rec), ensure_ascii=False),
                            ),
                        )
                        conn.execute(
                            "INSERT INTO fts_catalog (entity_type, entity_id, file_path, title, body) VALUES (?, ?, ?, ?, ?)",
                            ("experiment", rid, rel, rid, text[:4096]),
                        )
                except json.JSONDecodeError:
                    pass
            if rel == "AI/README.md":
                for idx, ln in enumerate(text.splitlines(), 1):
                    if ln.strip().startswith("|") and "---" not in ln and "Date" not in ln:
                        conn.execute(
                            "INSERT INTO fts_catalog (entity_type, entity_id, file_path, title, body) VALUES (?, ?, ?, ?, ?)",
                            ("ai_ledger", f"L{idx}", rel, "AI milestone", ln.strip()),
                        )

        removed = 0
        for stale in set(existing) - seen:
            removed += 1
            conn.execute("DELETE FROM fts_catalog WHERE file_path = ?", (stale,))
            conn.execute("DELETE FROM citations WHERE file_path = ?", (stale,))
            conn.execute("DELETE FROM manifests WHERE file_path = ?", (stale,))
            conn.execute("DELETE FROM experiments WHERE file_path = ?", (stale,))
            conn.execute("DELETE FROM files WHERE path = ?", (stale,))

        _, head = run_git(root, ["rev-parse", "--short", "HEAD"])
        now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        for k, v in [("schema_ver", SCHEMA_VERSION), ("git_head", head.strip()), ("built_at", now)]:
            conn.execute("INSERT OR REPLACE INTO meta (key, value) VALUES (?, ?)", (k, v))
        conn.execute("COMMIT")
        nfiles = conn.execute("SELECT COUNT(*) FROM files").fetchone()[0]
        nsyms = conn.execute("SELECT COUNT(*) FROM symbols").fetchone()[0]
        return nfiles, updated, removed, nsyms, time.perf_counter() - t0
    finally:
        conn.close()


def cmd_status(root: Path) -> int:
    rc, branch = run_git(root, ["rev-parse", "--abbrev-ref", "HEAD"])
    if rc == 0:
        _, st_out = run_git(root, ["status", "--porcelain"])
        dirty = len([l for l in st_out.splitlines() if l.strip()])
        vcs = f"git branch={branch.strip()} dirty={dirty}"
    else:
        vcs = f"non-git files={len(walk_repo_files(root))}"
    db_path = root / ".cache" / "catalog.sqlite"
    if db_path.exists():
        conn = open_db(db_path, readonly=True)
        try:
            nf = conn.execute("SELECT COUNT(*) FROM files").fetchone()[0]
            ns = conn.execute("SELECT COUNT(*) FROM symbols").fetchone()[0]
            ne = conn.execute("SELECT COUNT(*) FROM experiments").fetchone()[0]
            cat = f"catalog files={nf} symbols={ns} experiments={ne}"
        finally:
            conn.close()
    else:
        script_rel = rel_posix(Path(__file__).resolve(), root)
        py_bin = "python" if os.name == "nt" else "python3"
        cat = f"catalog unbuilt (run: {py_bin} -B {script_rel} reindex)"
    print(f"repo={root.name} | {vcs}")
    print(cat)
    ai_doc = root / "AI" / "README.md"
    if ai_doc.exists():
        all_lines = ai_doc.read_text(encoding="utf-8", errors="replace").splitlines()
        ledger_lines: list[str] = []
        in_ledger = False
        for ln in all_lines:
            if re.match(r"^##+\s+.*milestone\s+ledger", ln, re.IGNORECASE):
                in_ledger = True
                continue
            if in_ledger and re.match(r"^##\s+", ln):
                break
            if in_ledger:
                ledger_lines.append(ln)
        scan_lines = ledger_lines if in_ledger else all_lines
        rows = [
            ln.strip() for ln in scan_lines
            if ln.strip().startswith("|") and not set(ln.replace("|", "").strip()) <= {"-", ":", " "}
        ]
        data_rows = [r for r in rows if not r.lower().startswith(("| date", "| tool"))]
        if data_rows:
            print("recent AI milestones:")
            for r in data_rows[-3:]:
                print(f"  {r[:110]}")
        else:
            print("recent AI milestones: (none)")
    else:
        print("AI/README.md: MISSING")
    return 0


def is_allowed_root_md(name: str, tier: str) -> bool:
    if name in STRICT_ROOT_MD:
        return True
    if tier == "oss":
        return name in OSS_ROOT_MD or bool(README_LANG_RE.match(name))
    return False


def cmd_check(root: Path) -> int:
    fails: list[str] = []
    warns: list[str] = []
    hdr = parse_agents_header(root)
    mods: set[str] = set(hdr["modules"])  # type: ignore[arg-type]
    mode = str(hdr["mode"])
    ai_optional = str(hdr["ai"]) == "optional"
    root_tier = "oss" if (mods & OSS_ARCHETYPES) else "strict"
    secret_gate = bool(mods & SECRET_GUARD_MODULES)

    # [U2/P2] 2-Tier root markdown policy & AGENTS.md budget
    root_mds = sorted(p.name for p in root.iterdir() if p.is_file() and p.suffix.lower() == ".md")
    for md in root_mds:
        if md in STRICT_ROOT_MD:
            continue
        if STRAY_MD_RE.search(md) or UPPER_STRAY_RE.search(md):
            fails.append(f"[P1/P2] forbidden stray root doc: {md}")
            continue
        if not is_allowed_root_md(md, root_tier):
            if mode == "graft":
                warns.append(f"[P2/graft] pre-existing non-standard root doc: {md}")
            else:
                fails.append(f"[P2] root doc disallowed under tier={root_tier}: {md}")

    agents = root / "AGENTS.md"
    agents_lines = 0
    if agents.exists():
        agents_lines = len(agents.read_text(encoding="utf-8", errors="replace").splitlines())
        if agents_lines > 120:
            fails.append(f"[P2] AGENTS.md is {agents_lines} lines (limit <= 120)")

    # [U1/P1] Sole AI/README.md locus & stray artifact quarantine
    ai_doc = root / "AI" / "README.md"
    ai_lines = 0
    if not ai_doc.exists():
        if not ai_optional:
            fails.append("[P1] AI/README.md is missing")
    else:
        ai_lines = len(ai_doc.read_text(encoding="utf-8", errors="replace").splitlines())
        if ai_lines > 80:
            fails.append(f"[P1] AI/README.md is {ai_lines} lines (limit <= 80; archive/compact older rows)")

    all_files = walk_repo_files(root, include_external=False)
    rel_list = [rel_posix(p, root) for p in all_files]
    ignored = git_ignored_set(root, rel_list)

    lf_count = 0
    for fp, rel in zip(all_files, rel_list):
        if fp.is_symlink():
            fails.append(f"[P3] OS symlink forbidden: {rel}")
            continue
        if rel in ignored:
            continue
        in_ai = rel.startswith("AI/")
        if not in_ai:
            if fp.suffix.lower() == ".log":
                fails.append(f"[P1] stray log outside .cache/: {rel}")
            elif fp.suffix.lower() == ".md" and "/" in rel:
                if STRAY_MD_RE.search(fp.name) or UPPER_STRAY_RE.search(fp.name):
                    fails.append(f"[P1] stray AI/plan/audit doc outside AI/: {rel}")
        if secret_gate and is_secret_path(rel):
            fails.append(f"[SECRET] sensitive file not gitignored: {rel}")
        size = fp.stat().st_size
        if size > MAX_BLOB_BYTES:
            fails.append(f"[P3] file exceeds 10 MB ({size // (1024 * 1024)} MB): {rel}")
        if is_lf_enforced(fp):
            lf_count += 1
            if b"\r\n" in fp.read_bytes():
                fails.append(f"[P4] CRLF line endings forbidden (must be LF): {rel}")
        elif fp.suffix.lower() == ".ps1":
            raw = fp.read_bytes()
            if b"\n" in raw and b"\r\n" not in raw:
                fails.append(f"[P4] PowerShell script must use CRLF line endings: {rel}")

    rc, ls_out = run_git(root, ["ls-files", "-s"])
    if rc == 0:
        for line in ls_out.splitlines():
            parts = line.split("\t", 1)
            if len(parts) != 2:
                continue
            tracked = parts[1]
            if line.startswith("120000 "):
                fails.append(f"[P3] Git symlink object (mode 120000) forbidden: {tracked}")
            if is_secret_path(tracked):
                fails.append(f"[SECRET] sensitive file tracked in Git: {tracked}")

    for w in warns[:5]:
        print(f"WARN check: {w}")
    if fails:
        for msg in fails[:10]:
            print(f"FAIL check: {msg}")
        if len(fails) > 10:
            print(f"FAIL check: ... and {len(fails) - 10} more issues")
        return 1
    print(
        f"PASS check (tier={root_tier}, mode={mode}, files={len(all_files)}, "
        f"agents={agents_lines}L, ai={ai_lines}L, lf={lf_count}, secret_gate={'on' if secret_gate else 'git-only'})"
    )
    return 0


def fts_escape(query: str) -> str:
    return '"' + query.replace('"', '""') + '"'


def cmd_find(root: Path, query: str, kind: str | None, limit: int, readonly: bool) -> int:
    db_path = root / ".cache" / "catalog.sqlite"
    if not readonly:
        do_reindex(root, full=False)
    elif not db_path.exists():
        print("FAIL find: .cache/catalog.sqlite missing (run reindex on the primary host first)")
        return 1
    conn = open_db(db_path, readonly=True, immutable=readonly)
    try:
        q = query.strip()
        like = f"%{q}%"
        rows: list[tuple[str, str, str, str]] = []
        seen: set[tuple[str, str, str]] = set()

        def add_row(k: str, loc: str, name: str, snip: str) -> None:
            key = (k, loc, name)
            if key not in seen and len(rows) < limit:
                seen.add(key)
                clean = " ".join((snip or "").split())[:100]
                rows.append((k, loc, name, clean))

        if len(q) < 3 or kind in {"symbol", "citation", "manifest", "experiment", "file"}:
            if kind in (None, "symbol"):
                for r in conn.execute(
                    "SELECT file_path, line, kind, name, signature FROM symbols WHERE name LIKE ? COLLATE NOCASE ORDER BY (LOWER(name)=LOWER(?)) DESC, LENGTH(name) ASC LIMIT ?",
                    (like, q, limit),
                ):
                    add_row(r["kind"], f"{r['file_path']}:{r['line']}", r["name"], r["signature"] or "")
            if kind in (None, "citation"):
                for r in conn.execute(
                    "SELECT bib_key, file_path, line, year, title FROM citations WHERE bib_key LIKE ? COLLATE NOCASE OR title LIKE ? COLLATE NOCASE LIMIT ?",
                    (like, like, limit),
                ):
                    add_row("citation", f"{r['file_path']}:{r['line']}", r["bib_key"], f"{r['year'] or ''} {r['title']}")
            if kind in (None, "manifest"):
                for r in conn.execute(
                    "SELECT asset_id, source_kind, file_path, export_policy, local_path FROM manifests WHERE asset_id LIKE ? COLLATE NOCASE OR local_path LIKE ? COLLATE NOCASE LIMIT ?",
                    (like, like, limit),
                ):
                    add_row("manifest", r["file_path"], r["asset_id"], f"{r['source_kind']} {r['export_policy']} {r['local_path']}")
            if kind in (None, "experiment"):
                for r in conn.execute(
                    "SELECT run_id, file_path, status, metrics_json FROM experiments WHERE run_id LIKE ? COLLATE NOCASE OR status LIKE ? COLLATE NOCASE LIMIT ?",
                    (like, like, limit),
                ):
                    add_row("experiment", r["file_path"], r["run_id"], f"{r['status']} {r['metrics_json']}")
            if kind in (None, "file"):
                for r in conn.execute(
                    "SELECT path, kind, lines FROM files WHERE path LIKE ? COLLATE NOCASE ORDER BY LENGTH(path) ASC LIMIT ?",
                    (like, limit),
                ):
                    add_row("file", r["path"], Path(r["path"]).name, f"{r['kind']} lines={r['lines'] or 0}")

        if len(q) >= 3 and len(rows) < limit:
            sql = (
                "SELECT entity_type, entity_id, file_path, title, "
                "snippet(fts_catalog, 4, '[', ']', '...', 12) AS snip "
                "FROM fts_catalog WHERE fts_catalog MATCH ?"
            )
            params: list[object] = [fts_escape(q)]
            if kind:
                sql += " AND entity_type = ?"
                params.append(kind)
            sql += " ORDER BY bm25(fts_catalog) LIMIT ?"
            params.append(limit)
            for r in conn.execute(sql, params):
                add_row(r["entity_type"], r["file_path"], r["entity_id"], r["snip"] or r["title"])

        if not rows:
            print(f"NO_MATCH find: {q}")
            return 0
        print("kind\tlocation\tid\tsnippet")
        for r in rows[:limit]:
            print("\t".join(r))
        return 0
    finally:
        conn.close()


def cmd_sql(root: Path, query: str, limit: int, readonly: bool) -> int:
    db_path = root / ".cache" / "catalog.sqlite"
    if not db_path.exists():
        if readonly:
            print("FAIL sql: .cache/catalog.sqlite missing")
            return 1
        do_reindex(root, full=False)
    conn = open_db(db_path, readonly=True, immutable=readonly)
    try:
        cur = conn.execute(query)
        cols = [d[0] for d in (cur.description or [])]
        if cols:
            print("\t".join(cols))
            for row in cur.fetchmany(limit):
                print("\t".join("" if v is None else str(v) for v in row))
        return 0
    except sqlite3.Error as exc:
        print(f"FAIL sql: {exc}")
        return 1
    finally:
        conn.close()


def cmd_duck(root: Path, query: str) -> int:
    cli = shutil.which("duckdb")
    if cli:
        proc = subprocess.run([cli, "-readonly", "-c", query], cwd=root)
        return proc.returncode
    try:
        import duckdb  # type: ignore[import-not-found]
    except ImportError:
        hint = (
            "brew install duckdb"
            if sys.platform == "darwin"
            else "winget install DuckDB.cli"
        )
        print(f"INFO duck: duckdb not installed (install via '{hint}' or 'uv pip install duckdb')")
        return 1
    prev = Path.cwd()
    try:
        os.chdir(root)
        rel = duckdb.sql(query)
        if rel is not None:
            print(rel)
        return 0
    except Exception as exc:
        print(f"FAIL duck: {exc}")
        return 1
    finally:
        os.chdir(prev)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="repo.py", description="Self-contained polyglot repo search & checker")
    sub = parser.add_subparsers(dest="cmd", required=True)
    sub.add_parser("status", help="Compact session orientation")
    sub.add_parser("check", help="Run deterministic invariant & secret-boundary checks")
    p_re = sub.add_parser("reindex", help="Rebuild/update .cache/catalog.sqlite")
    p_re.add_argument("--full", action="store_true", help="Drop and rebuild from scratch")
    p_find = sub.add_parser("find", help="Search files, symbols, headings, citations, manifests, receipts")
    p_find.add_argument("query", help="Search string")
    p_find.add_argument("--kind", choices=["file", "symbol", "citation", "manifest", "experiment"])
    p_find.add_argument("--limit", type=int, default=15)
    p_find.add_argument("--readonly", action="store_true", help="Open with mode=ro&immutable=1 (WSL2 safe)")
    p_sql = sub.add_parser("sql", help="Run read-only SQL against .cache/catalog.sqlite")
    p_sql.add_argument("query")
    p_sql.add_argument("--limit", type=int, default=50)
    p_sql.add_argument("--readonly", action="store_true")
    p_duck = sub.add_parser("duck", help="Zero-copy SQL over Parquet/JSONL via DuckDB")
    p_duck.add_argument("query")

    args = parser.parse_args(argv)
    root = repo_root()
    if args.cmd == "status":
        return cmd_status(root)
    if args.cmd == "check":
        return cmd_check(root)
    if args.cmd == "reindex":
        nf, upd, rem, ns, dt = do_reindex(root, full=args.full)
        print(f"PASS reindex (files={nf}, updated={upd}, removed={rem}, symbols={ns}, elapsed={dt:.2f}s)")
        return 0
    if args.cmd == "find":
        return cmd_find(root, args.query, args.kind, args.limit, args.readonly)
    if args.cmd == "sql":
        return cmd_sql(root, args.query, args.limit, args.readonly)
    if args.cmd == "duck":
        return cmd_duck(root, args.query)
    return 1


if __name__ == "__main__":
    sys.exit(main())
