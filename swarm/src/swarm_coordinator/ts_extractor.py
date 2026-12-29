"""Stdlib-only TypeScript / TSX AST surface, import, barrel, and tsconfig extractor.

Zero external dependencies (no Node/tsc subprocess, no neural encoders, no paid APIs).
Used by `import_graph.py`, `rcu_overlay.py`, `symbols.py`, and `witness_abi.py` so the
deterministic B0-minimal coordinator has full TypeScript / TSX parity alongside Python.
"""

from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
from pathlib import Path, PurePosixPath
import posixpath
import re
from typing import Any, Callable, Container, Mapping

TS_SOURCE_SUFFIXES: tuple[str, ...] = (".ts", ".tsx", ".mts", ".cts")
TS_JS_SUFFIXES: tuple[str, ...] = (
    ".ts",
    ".tsx",
    ".mts",
    ".cts",
    ".js",
    ".jsx",
    ".mjs",
    ".cjs",
    ".d.ts",
    ".d.mts",
    ".d.cts",
)
TS_BARREL_FILENAMES: frozenset[str] = frozenset({
    "index.ts",
    "index.tsx",
    "index.mts",
    "index.cts",
    "index.js",
    "index.jsx",
    "index.mjs",
    "index.cjs",
})

_TOKEN_RE = re.compile(
    r"(?P<comment>//[^\r\n]*|/\*[\s\S]*?(?:\*/|\Z))"
    r"|(?P<string>\"(?:\\[\s\S]|[^\"\\])*\"|'(?:\\[\s\S]|[^'\\])*'|`(?:\\[\s\S]|[^`\\])*`)"
    r"|(?P<ident>[A-Za-z_$][\w$]*)"
    r"|(?P<number>\d+(?:\.\d+)?)"
    r"|(?P<op>=>|\.\.\.|\?\.|\?\?|===|!==|<=|>=|&&|\|\|)"
    r"|(?P<punct>[^\s])"
)
_JSONC_STRIP_RE = re.compile(
    r"(?P<string>\"(?:\\[\s\S]|[^\"\\])*\")"
    r"|(?P<comment>//[^\r\n]*|/\*[\s\S]*?(?:\*/|\Z))"
)
_TS_STOP_WORDS: frozenset[str] = frozenset({
    "abstract", "any", "as", "async", "await", "bigint", "boolean", "break", "case", "catch",
    "class", "const", "continue", "declare", "default", "delete", "do", "else", "enum", "export",
    "extends", "false", "finally", "for", "from", "function", "get", "if", "implements", "import",
    "in", "infer", "instanceof", "interface", "is", "keyof", "let", "module", "namespace", "never",
    "new", "null", "number", "object", "of", "override", "private", "protected", "public",
    "readonly", "return", "satisfies", "set", "static", "string", "super", "switch", "symbol",
    "this", "throw", "true", "try", "type", "typeof", "undefined", "unknown", "var", "void",
    "while", "yield",
})
_THROW_RE = re.compile(r"\bthrow\s+new\s+([A-Za-z_$][\w$]*)\s*\(")
_RETURN_OBJ_RE = re.compile(r"\breturn\s*\{([^{}]{1,240})\}")
_OBJ_KEY_RE = re.compile(
    r"(?:^|,)\s*(?:['\"]([A-Za-z0-9_$-]+)['\"]|([A-Za-z_$][\w$]*))\s*(?=:|\s*,|\s*$)"
)
_ROUTE_FLAG_RE = re.compile(r"""['"]((?:--[A-Za-z0-9_-]+|/[A-Za-z0-9_./:-]{2,40}))['"]""")


def is_ts_source_path(path: str) -> bool:
    """True for executable TypeScript source files (.ts, .tsx, .mts, .cts), excluding .d.*."""
    low = path.lower()
    if low.endswith((".d.ts", ".d.mts", ".d.cts")):
        return False
    return low.endswith(TS_SOURCE_SUFFIXES)


def is_ts_js_path(path: str) -> bool:
    """True for TypeScript / JavaScript source files (excluding .d.* declaration files)."""
    low = path.lower()
    if low.endswith((".d.ts", ".d.mts", ".d.cts")):
        return False
    return low.endswith((".ts", ".tsx", ".mts", ".cts", ".js", ".jsx", ".mjs", ".cjs"))


def is_ts_barrel_path(path: str) -> bool:
    """True for JS/TS directory barrel files (`index.ts`, `index.tsx`, `index.mts`, etc.)."""
    if not path:
        return False
    return PurePosixPath(path.replace("\\", "/")).name.lower() in TS_BARREL_FILENAMES


def _short_hash(text: str | None) -> str:
    if text is None:
        return "deleted"
    return hashlib.sha256(text.encode("utf-8", errors="replace")).hexdigest()[:12]


@dataclass(frozen=True)
class TsToken:
    kind: str  # ident | string | number | op | punct
    value: str
    line: int
    start: int
    end: int


@dataclass(frozen=True)
class TsSymbolSpan:
    name: str
    kind: str  # function | arrow_function | class | method | interface | type | enum | const
    exported: bool
    signature: str
    sig_hash: str
    body_hash: str
    start_line: int
    end_line: int
    contract_hash: str = ""
    contract_summary: str = ""
    normalized_body: str = ""


@dataclass(frozen=True)
class TsImportBinding:
    specifier: str
    imported_name: str  # original name in target module ("*" for star/namespace/side-effect, "default" for default)
    local_name: str  # local name in importer or exported alias in re-export
    is_reexport: bool
    is_type_only: bool
    is_namespace: bool = False
    is_side_effect: bool = False
    line: int = 1


@dataclass(frozen=True)
class TsBarrelSurface:
    defined_symbols: frozenset[str]
    named_reexports: Mapping[str, tuple[str, str]]  # exported_name -> (specifier, original_name)
    star_reexports: tuple[str, ...]
    namespace_reexports: Mapping[str, str]  # exported_ns -> specifier


@dataclass(frozen=True)
class TsFileSurface:
    path: str
    api_hash: str
    body_hash: str
    symbols: tuple[TsSymbolSpan, ...]
    references: tuple[str, ...]

    def symbol_map(self) -> dict[str, TsSymbolSpan]:
        return {s.name: s for s in self.symbols}


def tokenize_ts(source: str) -> list[TsToken]:
    """Tokenize TypeScript/JS source, stripping comments while keeping exact 1-based lines."""
    tokens: list[TsToken] = []
    line = 1
    cursor = 0
    for match in _TOKEN_RE.finditer(source):
        line += source.count("\n", cursor, match.start())
        cursor = match.end()
        kind = match.lastgroup
        if kind == "comment" or kind is None:
            line += match.group(0).count("\n")
            continue
        tok_line = line
        line += match.group(0).count("\n")
        tokens.append(
            TsToken(kind=kind, value=match.group(0), line=tok_line, start=match.start(), end=match.end())
        )
    return tokens


def _tokens_to_stripped(tokens: list[TsToken]) -> str:
    if not tokens:
        return ""
    lines: dict[int, list[str]] = {}
    for tok in tokens:
        lines.setdefault(tok.line, []).append(tok.value)
    return "\n".join(" ".join(lines[ln]) for ln in sorted(lines))


def strip_ts_comments(source: str) -> str:
    """Return comment-stripped source with normalized single-space separation per line."""
    return _tokens_to_stripped(tokenize_ts(source))


_TS_STRIP_NON_CODE_RE = re.compile(
    r"//[^\n]*"
    r"|/\*[\s\S]*?\*/"
    r"|`(?:\\.|[^`\\])*`"
    r'|"(?:\\.|[^"\\\n])*"'
    r"|'(?:\\.|[^'\\\n])*'"
)
_TS_FAST_IDENT_RE = re.compile(r"[A-Za-z_$][A-Za-z0-9_$]*")
_TS_IMPORT_CLAUSE_RE = re.compile(
    r"\bimport\s+(?:type\s+)?(?P<clause>[^;{}()]*|\{[^;{}]*\}|[^{};()]*,\s*\{[^;{}]*\})\s+from\b"
)
_TS_TOP_DECL_RE = re.compile(
    r"^[ \t]*(?:export[ \t]+)?(?:default[ \t]+)?(?:declare[ \t]+)?(?:abstract[ \t]+)?"
    r"(?:async[ \t]+)?(?:function\*?|class|interface|type|enum|const|let|var)[ \t]+"
    r"([A-Za-z_$][A-Za-z0-9_$]*)",
    re.MULTILINE,
)


def extract_ts_references(source: str) -> tuple[str, ...]:
    """Fast C-regex reference extractor for TS/TSX caller-side witness matching.

    Avoids full token/symbol/contract parsing while preserving PR #2525 semantics:
    explicitly imported identifiers are prioritized ahead of body identifiers so
    high-reference files never lose imported symbols to the 2048-entry cap.
    """
    if not source:
        return ()
    code = _TS_STRIP_NON_CODE_RE.sub(" ", source)
    defined = set(_TS_TOP_DECL_RE.findall(code))
    imported_refs: set[str] = set()
    for m in _TS_IMPORT_CLAUSE_RE.finditer(code):
        clause = m.group("clause")
        for ident in _TS_FAST_IDENT_RE.findall(clause):
            if len(ident) >= 3 and ident not in _TS_STOP_WORDS and ident not in defined:
                imported_refs.add(ident)
    all_refs = {
        ident
        for ident in _TS_FAST_IDENT_RE.findall(code)
        if len(ident) >= 3 and ident not in _TS_STOP_WORDS and ident not in defined
    }
    ordered_imports = sorted(imported_refs)
    remaining_refs = sorted(all_refs - imported_refs)
    return tuple((ordered_imports + remaining_refs)[:2048])


def _unquote(raw: str) -> str:
    if len(raw) >= 2 and raw[0] in ("'", '"', "`") and raw[-1] == raw[0]:
        return raw[1:-1]
    return raw


def _find_matching(tokens: list[TsToken], start_idx: int, open_ch: str, close_ch: str, limit: int | None = None) -> int:
    end = len(tokens) if limit is None else min(limit, len(tokens))
    depth = 0
    for idx in range(start_idx, end):
        val = tokens[idx].value
        if val == open_ch:
            depth += 1
        elif val == close_ch:
            depth -= 1
            if depth == 0:
                return idx
    return max(start_idx, end - 1)


def _find_matching_angle(tokens: list[TsToken], start_idx: int, limit: int | None = None) -> int:
    """Match a TypeScript generic `<...>` list safely without overrunning JSX or `<` comparisons."""
    end = len(tokens) if limit is None else min(limit, len(tokens))
    depth = 0
    brace = paren = 0
    for idx in range(start_idx, end):
        val = tokens[idx].value
        if val == "<":
            depth += 1
        elif val == ">":
            depth -= 1
            if depth == 0:
                return idx
        elif val == "{":
            brace += 1
        elif val == "}":
            if brace == 0:
                return start_idx
            brace -= 1
        elif val == "(":
            paren += 1
        elif val == ")":
            if paren == 0:
                return start_idx
            paren -= 1
        elif val == ";" and brace == 0 and paren == 0:
            return start_idx
    return start_idx


_TOP_LEVEL_DECL_STARTERS = frozenset(
    {
        "export",
        "import",
        "function",
        "async",
        "class",
        "interface",
        "type",
        "enum",
        "const",
        "let",
        "var",
        "declare",
        "abstract",
        "@",
    }
)
_STMT_CONTINUATION_OPS = frozenset(
    {
        "=", "|", "&", ",", "+", "-", "*", "/", "%", "?", ":", "=>", "(", "[", "{", "<", ">", ".",
        "&&", "||", "??", "typeof", "keyof", "readonly", "extends", "infer", "as", "is", "in",
        "return", "yield", "await", "new",
    }
)


def _find_statement_end(tokens: list[TsToken], start_idx: int) -> int:
    """Scan until top-level `;`, closing `}`, or a newline-separated top-level declaration."""
    brace = paren = bracket = 0
    for idx in range(start_idx, len(tokens)):
        val = tokens[idx].value
        if (
            idx > start_idx
            and brace == 0
            and paren == 0
            and bracket == 0
            and tokens[idx].line > tokens[idx - 1].line
            and val in _TOP_LEVEL_DECL_STARTERS
            and tokens[idx - 1].value not in _STMT_CONTINUATION_OPS
        ):
            return idx - 1
        if val == "{":
            brace += 1
        elif val == "}":
            brace = max(0, brace - 1)
            if brace == 0 and paren == 0 and bracket == 0:
                if idx + 1 < len(tokens) and tokens[idx + 1].value == ";":
                    return idx + 1
                return idx
        elif val == "(":
            paren += 1
        elif val == ")":
            paren = max(0, paren - 1)
        elif val == "[":
            bracket += 1
        elif val == "]":
            bracket = max(0, bracket - 1)
        elif val == ";" and brace == 0 and paren == 0 and bracket == 0:
            return idx
    return max(start_idx, len(tokens) - 1)


_NO_SPACE_BEFORE = frozenset({",", ".", ";", ":", ")", "]", ">", "?"})
_NO_SPACE_AFTER = frozenset({"(", "[", "<", "."})


def _join_tokens(tokens: list[TsToken], start_idx: int, end_idx: int) -> str:
    if start_idx > end_idx or start_idx < 0 or end_idx >= len(tokens):
        return ""
    out: list[str] = []
    prev_val = ""
    for tok in tokens[start_idx : end_idx + 1]:
        val = tok.value
        if out:
            if tok.kind != "string" and val in _NO_SPACE_BEFORE:
                pass
            elif prev_val in _NO_SPACE_AFTER:
                pass
            else:
                out.append(" ")
        out.append(val)
        prev_val = "" if tok.kind == "string" else val
    return "".join(out).strip()


def _extract_contract_info(body_text: str) -> tuple[str, str]:
    anchors: set[str] = set()
    for err in _THROW_RE.findall(body_text):
        anchors.add(f"throw:{err}")
    for block in _RETURN_OBJ_RE.findall(body_text):
        for quoted, ident in _OBJ_KEY_RE.findall(block):
            key = quoted or ident
            if key and key not in _TS_STOP_WORDS:
                anchors.add(f"ret_key:{key}")
    for lit in _ROUTE_FLAG_RE.findall(body_text):
        anchors.add(f"lit:{lit}")
    if not anchors:
        return "", ""
    parts: list[str] = []
    ret_keys = sorted(a[8:] for a in anchors if a.startswith("ret_key:"))
    throws = sorted(a[6:] for a in anchors if a.startswith("throw:"))
    lits = sorted(a[4:] for a in anchors if a.startswith("lit:"))
    if ret_keys:
        parts.append("returns{" + ",".join(ret_keys[:8]) + "}")
    if throws:
        parts.append("throws(" + ",".join(throws[:6]) + ")")
    if lits:
        parts.append("lits(" + ",".join(lits[:6]) + ")")
    summary = " ".join(parts)
    return _short_hash("\n".join(sorted(anchors))), summary


# ---------------------------------------------------------------------------
# tsconfig.json loading and TS/TSX import path resolution
# ---------------------------------------------------------------------------


def strip_jsonc_comments(text: str) -> str:
    """Strip // and /* */ comments outside JSON strings and trailing commas."""
    out = _JSONC_STRIP_RE.sub(lambda m: m.group("string") or "", text)
    return re.sub(r",\s*([}\]])", r"\1", out)


def _norm_repo_rel(path: str) -> str:
    norm = posixpath.normpath(path.replace("\\", "/")).lstrip("./")
    return "" if norm == "." else norm


def load_tsconfig_from_reader(
    files: Container[str],
    read_source: Callable[[str], str],
    config_rel: str = "tsconfig.json",
    *,
    _seen: set[str] | None = None,
) -> dict[str, Any]:
    """Load tsconfig.json via ``(files, read_source)`` with recursive ``extends`` resolution.

    Returned ``paths`` entries are already normalized relative to the repository root
    (tagged with ``_paths_repo_relative: True``) so nested ``tsconfig.json`` files and
    cross-directory ``extends`` chains resolve deterministically without double-joining.
    """
    seen = _seen if _seen is not None else set()
    norm_cfg = _norm_repo_rel(config_rel)
    if not norm_cfg or norm_cfg in seen or norm_cfg not in files:
        return {"baseUrl": "", "paths": {}, "_paths_repo_relative": True}
    seen.add(norm_cfg)
    raw_text = read_source(norm_cfg)
    if not raw_text:
        return {"baseUrl": "", "paths": {}, "_paths_repo_relative": True}
    try:
        raw = json.loads(strip_jsonc_comments(raw_text))
    except json.JSONDecodeError:
        return {"baseUrl": "", "paths": {}, "_paths_repo_relative": True}
    if not isinstance(raw, dict):
        return {"baseUrl": "", "paths": {}, "_paths_repo_relative": True}

    cfg_dir = posixpath.dirname(norm_cfg)
    merged_base = ""
    has_base_url = False
    merged_paths: dict[str, list[str]] = {}

    extends = raw.get("extends")
    extends_list = (
        [extends]
        if isinstance(extends, str)
        else ([e for e in extends if isinstance(e, str)] if isinstance(extends, list) else [])
    )
    for ext in extends_list:
        if not ext.startswith((".", "/")):
            continue
        ext_rel = _norm_repo_rel(posixpath.join(cfg_dir, ext) if cfg_dir else ext)
        if not ext_rel.endswith(".json"):
            ext_rel += ".json"
        parent_cfg = load_tsconfig_from_reader(files, read_source, ext_rel, _seen=seen)
        if parent_cfg.get("hasBaseUrl") or parent_cfg.get("baseUrl"):
            has_base_url = True
            merged_base = str(parent_cfg.get("baseUrl") or "")
        for pat, targets in (parent_cfg.get("paths") or {}).items():
            merged_paths[pat] = list(targets)

    opts = raw.get("compilerOptions")
    if isinstance(opts, dict):
        if isinstance(opts.get("baseUrl"), str) and opts["baseUrl"].strip():
            has_base_url = True
            raw_base = opts["baseUrl"].strip()
            joined = posixpath.join(cfg_dir, raw_base) if cfg_dir else raw_base
            merged_base = _norm_repo_rel(joined)
        raw_paths = opts.get("paths")
        if isinstance(raw_paths, dict):
            anchor = merged_base if has_base_url else cfg_dir
            for pat, targets in raw_paths.items():
                if isinstance(pat, str) and isinstance(targets, list):
                    resolved_targets: list[str] = []
                    for t in targets:
                        if not isinstance(t, str) or not t.strip():
                            continue
                        joined = posixpath.join(anchor, t.strip()) if anchor else t.strip()
                        norm_t = _norm_repo_rel(joined)
                        if norm_t and not norm_t.startswith(".."):
                            resolved_targets.append(norm_t)
                    if resolved_targets:
                        merged_paths[pat] = resolved_targets

    return {
        "baseUrl": merged_base,
        "hasBaseUrl": has_base_url,
        "paths": merged_paths,
        "configDir": cfg_dir,
        "_paths_repo_relative": True,
    }


def load_tsconfig_for_repo(repo_root: Path | str, config_rel: str = "tsconfig.json") -> dict[str, Any]:
    """Load tsconfig.json from a filesystem repository root."""
    root = Path(repo_root).resolve()

    class _DiskFiles:
        def __contains__(self, rel: object) -> bool:
            if not isinstance(rel, str) or not rel or rel.startswith("/") or ".." in rel.split("/"):
                return False
            return (root / rel).is_file()

    def _read(rel: str) -> str:
        try:
            return (root / rel).read_text(encoding="utf-8", errors="replace")
        except OSError:
            return ""

    return load_tsconfig_from_reader(_DiskFiles(), _read, config_rel)


def find_tsconfig_for_importer(
    files: Container[str],
    read_source: Callable[[str], str],
    importer_path: str,
    *,
    cache: dict[str, dict[str, Any]] | None = None,
) -> dict[str, Any] | None:
    """Find and load the nearest ancestor ``tsconfig.json`` for ``importer_path``."""
    cur_dir = posixpath.dirname(_norm_repo_rel(importer_path))
    while True:
        cand = f"{cur_dir}/tsconfig.json" if cur_dir else "tsconfig.json"
        if cand in files:
            if cache is not None and cand in cache:
                cfg = cache[cand]
            else:
                cfg = load_tsconfig_from_reader(files, read_source, cand)
                if cache is not None:
                    cache[cand] = cfg
            if cfg.get("hasBaseUrl") or cfg.get("baseUrl") or cfg.get("paths"):
                return cfg
        if not cur_dir:
            break
        cur_dir = posixpath.dirname(cur_dir)
    return None


def _candidate_ts_paths(base: str, files: Container[str], *, structural: bool = False) -> list[str]:
    norm = _norm_repo_rel(base)
    if not norm or norm.startswith(".."):
        return []
    hits: list[str] = []

    def _add(cand: str) -> None:
        if structural and cand.endswith((".d.ts", ".d.mts", ".d.cts")):
            return
        if cand in files and cand not in hits:
            hits.append(cand)

    # Exact match first
    _add(norm)

    # TypeScript ESM `.js`/`.jsx`/`.mjs`/`.cjs` -> `.ts`/`.tsx`/`.mts`/`.cts` mapping
    if norm.endswith(".js"):
        stem = norm[:-3]
        for ext in (".ts", ".tsx", ".mts", ".cts"):
            _add(stem + ext)
        if not hits:
            _add(stem + ".d.ts")
    elif norm.endswith(".jsx"):
        stem = norm[:-4]
        for ext in (".tsx", ".ts"):
            _add(stem + ext)
    elif norm.endswith(".mjs"):
        stem = norm[:-4]
        for ext in (".mts", ".ts"):
            _add(stem + ext)
        if not hits:
            _add(stem + ".d.mts")
    elif norm.endswith(".cjs"):
        stem = norm[:-4]
        for ext in (".cts", ".ts"):
            _add(stem + ext)
        if not hits:
            _add(stem + ".d.cts")

    # Extensionless file and directory index barrel candidates
    if not hits or structural:
        concrete_exts = (".ts", ".tsx", ".mts", ".cts", ".js", ".jsx", ".mjs", ".cjs")
        decl_exts = (".d.ts", ".d.mts", ".d.cts")
        for ext in concrete_exts:
            _add(norm + ext)
            _add(f"{norm}/index{ext}")
        if not hits:
            for ext in decl_exts:
                _add(norm + ext)
                _add(f"{norm}/index{ext}")
    return hits


def resolve_ts_import_specifier(
    specifier: str,
    importer_path: str,
    files: Container[str],
    *,
    tsconfig: Mapping[str, Any] | None = None,
    structural: bool = False,
) -> list[str]:
    """Resolve a TS/TSX/JS import specifier via relative paths, ESM .js->.ts, and tsconfig paths."""
    spec = (specifier or "").strip()
    if not spec:
        return []

    if spec.startswith(("./", "../")) or spec in (".", ".."):
        parent = posixpath.dirname(_norm_repo_rel(importer_path))
        joined = posixpath.normpath(posixpath.join(parent, spec))
        if joined == ".":
            return [f"index{ext}" for ext in TS_JS_SUFFIXES if f"index{ext}" in files]
        return _candidate_ts_paths(joined, files, structural=structural)

    if not tsconfig:
        return []

    base_url = _norm_repo_rel(str(tsconfig.get("baseUrl") or ""))
    paths_repo_rel = bool(tsconfig.get("_paths_repo_relative"))
    cfg_dir = _norm_repo_rel(str(tsconfig.get("configDir") or ""))
    paths_map = tsconfig.get("paths") or {}

    if isinstance(paths_map, Mapping) and paths_map:
        # 1. Exact alias matches first
        exact_targets = paths_map.get(spec)
        if isinstance(exact_targets, (list, tuple)):
            for rep in exact_targets:
                if not isinstance(rep, str):
                    continue
                if paths_repo_rel:
                    full = rep
                else:
                    anchor = base_url or cfg_dir
                    full = posixpath.join(anchor, rep) if anchor else rep
                resolved = _candidate_ts_paths(full, files, structural=structural)
                if resolved:
                    return resolved

        # 2. Wildcard alias matches, longest prefix first (TypeScript resolution order)
        wildcard_items: list[tuple[int, str, str, tuple[str, ...]]] = []
        for pattern, replacements in paths_map.items():
            if not isinstance(pattern, str) or "*" not in pattern:
                continue
            if not isinstance(replacements, (list, tuple)):
                continue
            prefix, _, suffix = pattern.partition("*")
            if spec.startswith(prefix) and spec.endswith(suffix) and len(spec) >= len(prefix) + len(suffix):
                wildcard_items.append(
                    (len(prefix), prefix, suffix, tuple(r for r in replacements if isinstance(r, str)))
                )
        wildcard_items.sort(key=lambda item: item[0], reverse=True)
        for _, prefix, suffix, replacements in wildcard_items:
            matched = spec[len(prefix) : len(spec) - len(suffix) if suffix else None]
            for rep in replacements:
                target = rep.replace("*", matched)
                if paths_repo_rel:
                    full = target
                else:
                    anchor = base_url or cfg_dir
                    full = posixpath.join(anchor, target) if anchor else target
                resolved = _candidate_ts_paths(full, files, structural=structural)
                if resolved:
                    return resolved

    # 3. baseUrl fallback for bare non-relative imports
    raw_base = str(tsconfig.get("baseUrl") or "").strip()
    if base_url or tsconfig.get("hasBaseUrl") or raw_base == ".":
        target = posixpath.join(base_url, spec) if base_url else spec
        return _candidate_ts_paths(target, files, structural=structural)
    return []


# ---------------------------------------------------------------------------
# Import / Re-export & Barrel extraction
# ---------------------------------------------------------------------------


def extract_ts_import_bindings(source: str) -> tuple[TsImportBinding, ...]:
    """Extract ESM/TS import and re-export bindings with exact original + local/alias names."""
    tokens = tokenize_ts(source)
    bindings: list[TsImportBinding] = []
    i = 0
    n = len(tokens)
    while i < n:
        val = tokens[i].value
        # Dynamic import('...') or CommonJS require('...')
        if val in ("import", "require") and i + 2 < n and tokens[i + 1].value == "(":
            if tokens[i + 2].kind == "string":
                spec = _unquote(tokens[i + 2].value)
                if spec:
                    bindings.append(
                        TsImportBinding(
                            specifier=spec,
                            imported_name="*",
                            local_name="*",
                            is_reexport=False,
                            is_type_only=False,
                            is_namespace=True,
                            line=tokens[i].line,
                        )
                    )
                i += 3
                continue

        if val not in ("import", "export"):
            i += 1
            continue

        is_reexport = val == "export"
        start_line = tokens[i].line
        j = i + 1
        if j >= n:
            break

        # Side-effect import: `import './polyfill';`
        if not is_reexport and tokens[j].kind == "string":
            spec = _unquote(tokens[j].value)
            if spec:
                bindings.append(
                    TsImportBinding(
                        specifier=spec,
                        imported_name="*",
                        local_name="",
                        is_reexport=False,
                        is_type_only=False,
                        is_side_effect=True,
                        line=start_line,
                    )
                )
            i = j + 1
            continue

        stmt_type_only = False
        if tokens[j].value == "type" and (
            (j + 1 < n and tokens[j + 1].value in ("{", "*"))
            or (j + 2 < n and tokens[j + 1].kind == "ident" and tokens[j + 2].value in ("from", ","))
        ):
            stmt_type_only = True
            j += 1

        if is_reexport and (j >= n or tokens[j].value not in ("{", "*")):
            i += 1
            continue

        pending: list[tuple[str, str, bool, bool]] = []  # (orig, local, is_type, is_ns)
        specifier: str | None = None
        k = j
        while k < n and tokens[k].value != ";":
            tk = tokens[k].value
            if tk == "from" and k + 1 < n and tokens[k + 1].kind == "string":
                specifier = _unquote(tokens[k + 1].value)
                k += 2
                break
            if tk == "*":
                if k + 2 < n and tokens[k + 1].value == "as" and tokens[k + 2].kind == "ident":
                    pending.append(("*", tokens[k + 2].value, stmt_type_only, True))
                    k += 3
                else:
                    pending.append(("*", "*", stmt_type_only, True))
                    k += 1
                continue
            if tk == "{":
                close = _find_matching(tokens, k, "{", "}")
                m = k + 1
                while m < close:
                    if tokens[m].value == ",":
                        m += 1
                        continue
                    item_type = stmt_type_only
                    if tokens[m].value == "type" and m + 1 < close and tokens[m + 1].kind == "ident":
                        item_type = True
                        m += 1
                    if m < close and tokens[m].kind == "ident":
                        orig = tokens[m].value
                        local = orig
                        m += 1
                        if m + 1 < close and tokens[m].value == "as" and tokens[m + 1].kind == "ident":
                            local = tokens[m + 1].value
                            m += 2
                        pending.append((orig, local, item_type, False))
                    else:
                        m += 1
                k = close + 1
                continue
            if tokens[k].kind == "ident" and tk not in ("as", "from"):
                # Default import: `import Foo from './foo'`
                pending.append(("default", tk, stmt_type_only, False))
            k += 1

        if specifier is not None:
            for orig, local, item_type, is_ns in pending:
                bindings.append(
                    TsImportBinding(
                        specifier=specifier,
                        imported_name=orig,
                        local_name=local,
                        is_reexport=is_reexport,
                        is_type_only=item_type,
                        is_namespace=is_ns,
                        line=start_line,
                    )
                )
            i = k
        else:
            i += 1
    return tuple(bindings)


def extract_ts_member_accesses(source: str, aliases: Container[str]) -> dict[str, set[str]]:
    """Collect ``alias.member`` property accesses for namespace imports in TS/JS source."""
    if not aliases:
        return {}
    tokens = tokenize_ts(source)
    refs: dict[str, set[str]] = {}
    n = len(tokens)
    for idx in range(n - 2):
        if (
            tokens[idx].kind == "ident"
            and tokens[idx].value in aliases
            and tokens[idx + 1].value in (".", "?.")
            and tokens[idx + 2].kind == "ident"
        ):
            refs.setdefault(tokens[idx].value, set()).add(tokens[idx + 2].value)
    return refs


def parse_ts_barrel(source: str) -> TsBarrelSurface:
    """Parse a TS/JS barrel file (`index.ts`, `index.tsx`, etc.) into defined symbols + re-exports."""
    surf = extract_ts_surface("index.ts", source)
    defined = frozenset(s.name for s in surf.symbols if "." not in s.name)
    bindings = extract_ts_import_bindings(source)

    # Track local imports in case the barrel does `import { foo } from './mod'; export { foo };`
    local_imports: dict[str, tuple[str, str]] = {}
    named_reexports: dict[str, tuple[str, str]] = {}
    star_reexports: list[str] = []
    namespace_reexports: dict[str, str] = {}

    for b in bindings:
        if not b.is_reexport:
            if not b.is_side_effect and b.local_name and b.local_name != "*":
                local_imports[b.local_name] = (b.specifier, b.imported_name)
            continue
        if b.is_namespace:
            if b.local_name == "*":
                if b.specifier not in star_reexports:
                    star_reexports.append(b.specifier)
            else:
                namespace_reexports[b.local_name] = b.specifier
        else:
            named_reexports[b.local_name] = (b.specifier, b.imported_name)

    # Also detect `export { foo, bar as baz };` (without `from`) referencing `local_imports`.
    if local_imports:
        tokens = tokenize_ts(source)
        i = 0
        n = len(tokens)
        while i < n:
            if tokens[i].value == "export":
                j = i + 1
                if j < n and tokens[j].value == "type":
                    j += 1
                if j < n and tokens[j].value == "{":
                    close = _find_matching(tokens, j, "{", "}")
                    has_from = close + 1 < n and tokens[close + 1].value == "from"
                    if not has_from:
                        m = j + 1
                        while m < close:
                            if tokens[m].value == ",":
                                m += 1
                                continue
                            if tokens[m].value == "type" and m + 1 < close and tokens[m + 1].kind == "ident":
                                m += 1
                            if m < close and tokens[m].kind == "ident":
                                local = tokens[m].value
                                exported = local
                                m += 1
                                if m + 1 < close and tokens[m].value == "as" and tokens[m + 1].kind == "ident":
                                    exported = tokens[m + 1].value
                                    m += 2
                                if local in local_imports and exported not in defined:
                                    named_reexports[exported] = local_imports[local]
                            else:
                                m += 1
                    i = close + 1
                    continue
            i += 1

    return TsBarrelSurface(
        defined_symbols=defined,
        named_reexports=named_reexports,
        star_reexports=tuple(star_reexports),
        namespace_reexports=namespace_reexports,
    )


# ---------------------------------------------------------------------------
# Brace-balanced TS/TSX symbol surface extraction
# ---------------------------------------------------------------------------


def _find_fn_body_open(tokens: list[TsToken], start_idx: int, *, limit: int | None = None) -> int:
    """Scan past function/method params and return type (including inline object types) to body `{` or `;`."""
    end = len(tokens) if limit is None else min(limit, len(tokens))
    k = start_idx
    in_return_type = False
    while k < end:
        val = tokens[k].value
        if val == ";":
            return k
        if val == "(":
            k = _find_matching(tokens, k, "(", ")", limit=end) + 1
            continue
        if val == "<":
            k = _find_matching_angle(tokens, k, limit=end) + 1
            continue
        if val == "[":
            k = _find_matching(tokens, k, "[", "]", limit=end) + 1
            continue
        if val == ":":
            in_return_type = True
            k += 1
            continue
        if val == "{":
            if (
                in_return_type
                and k > start_idx
                and tokens[k - 1].value
                in (":", "|", "&", "=>", "(", "?", "is", "keyof", "readonly", "extends", "infer")
            ):
                close_i = _find_matching(tokens, k, "{", "}", limit=end)
                next_i = close_i + 1
                if next_i < end:
                    nxt = tokens[next_i].value
                    if nxt == "{":
                        return next_i
                    if nxt in ("|", "&", "[", "=>"):
                        k = next_i
                        continue
                    if nxt == ";":
                        return next_i
            return k
        k += 1
    return k


def _extract_class_methods(
    tokens: list[TsToken],
    class_name: str,
    class_exported: bool,
    body_open: int,
    body_close: int,
) -> list[TsSymbolSpan]:
    """Extract method spans inside a TypeScript class body."""
    methods: list[TsSymbolSpan] = []
    i = body_open + 1
    while i < body_close:
        if tokens[i].value == "@":
            i += 2
            if i < body_close and tokens[i].value == "(":
                i = _find_matching(tokens, i, "(", ")", limit=body_close) + 1
            continue
        start_i = i
        modifiers: list[str] = []
        while i < body_close and tokens[i].value in (
            "public", "private", "protected", "static", "readonly", "async", "abstract", "override", "get", "set"
        ):
            modifiers.append(tokens[i].value)
            i += 1
        if i >= body_close or tokens[i].kind != "ident":
            i += 1
            continue
        m_name = tokens[i].value
        j = i + 1
        if j < body_close and tokens[j].value == "<":
            j = _find_matching_angle(tokens, j, limit=body_close) + 1
        if j < body_close and tokens[j].value == "(":
            p_close = _find_matching(tokens, j, "(", ")", limit=body_close)
            k = _find_fn_body_open(tokens, p_close + 1, limit=body_close)
            if k < body_close and tokens[k].value == "{":
                m_close = _find_matching(tokens, k, "{", "}", limit=body_close)
                sig = _join_tokens(tokens, start_i, k - 1)
                norm_body = _join_tokens(tokens, start_i, m_close)
                ch, csum = _extract_contract_info(norm_body)
                methods.append(
                    TsSymbolSpan(
                        name=f"{class_name}.{m_name}",
                        kind="method",
                        exported=class_exported and "private" not in modifiers,
                        signature=sig,
                        sig_hash=_short_hash(sig),
                        body_hash=_short_hash(norm_body),
                        start_line=tokens[start_i].line,
                        end_line=tokens[m_close].line,
                        contract_hash=ch,
                        contract_summary=csum,
                        normalized_body=norm_body,
                    )
                )
                i = m_close + 1
                continue
        end_i = _find_statement_end(tokens, i)
        i = min(end_i + 1, body_close)
    return methods


def extract_ts_surface(path: str, source: str) -> TsFileSurface:
    """Extract brace-balanced TypeScript/TSX symbols, spans, signatures, contracts, and references."""
    tokens = tokenize_ts(source)
    symbols: list[TsSymbolSpan] = []
    defined: set[str] = set()
    i = 0
    n = len(tokens)
    brace_depth = 0

    while i < n:
        val = tokens[i].value
        if val == "{":
            brace_depth += 1
            i += 1
            continue
        if val == "}":
            brace_depth = max(0, brace_depth - 1)
            i += 1
            continue
        if brace_depth > 0:
            i += 1
            continue

        # Skip top-level decorators: `@Decorator(...)`
        while i < n and tokens[i].value == "@":
            i += 1
            while i < n and (tokens[i].kind == "ident" or tokens[i].value == "."):
                i += 1
            if i < n and tokens[i].value == "(":
                i = _find_matching(tokens, i, "(", ")") + 1
        if i >= n:
            break

        start_i = i
        exported = False
        is_default = False
        if tokens[i].value == "export":
            exported = True
            i += 1
            if i < n and tokens[i].value == "default":
                is_default = True
                i += 1
            if i < n and tokens[i].value in ("{", "*"):
                i = _find_statement_end(tokens, i) + 1
                continue
            if i < n and tokens[i].value == "type" and i + 1 < n and tokens[i + 1].value in ("{", "*"):
                i = _find_statement_end(tokens, i) + 1
                continue

        while i < n and tokens[i].value in ("declare", "abstract", "async"):
            i += 1
        if i >= n:
            break
        kw = tokens[i].value

        # 1. Function declaration (including anonymous `export default function(...)` and overloads)
        if kw == "function" and i + 1 < n and (
            tokens[i + 1].kind == "ident" or (is_default and tokens[i + 1].value in ("(", "<"))
        ):
            if tokens[i + 1].kind == "ident":
                name = tokens[i + 1].value
                k = i + 2
            else:
                name = "default"
                k = i + 1
            k = _find_fn_body_open(tokens, k)
            end_i = _find_matching(tokens, k, "{", "}") if k < n and tokens[k].value == "{" else min(k, n - 1)
            sig = _join_tokens(tokens, start_i, max(start_i, k - 1))
            norm_body = _join_tokens(tokens, start_i, end_i)
            ch, csum = _extract_contract_info(norm_body)
            prev_idx = next((idx for idx, s in enumerate(symbols) if s.name == name and s.kind == "function"), None)
            if prev_idx is not None:
                prev = symbols[prev_idx]
                merged_sig = f"{prev.signature}; {sig}"
                merged_body = f"{prev.normalized_body}\n{norm_body}"
                m_ch, m_csum = _extract_contract_info(merged_body)
                symbols[prev_idx] = TsSymbolSpan(
                    name=name,
                    kind="function",
                    exported=prev.exported or exported,
                    signature=merged_sig,
                    sig_hash=_short_hash(merged_sig),
                    body_hash=_short_hash(merged_body),
                    start_line=prev.start_line,
                    end_line=tokens[end_i].line,
                    contract_hash=m_ch,
                    contract_summary=m_csum,
                    normalized_body=merged_body,
                )
            else:
                symbols.append(
                    TsSymbolSpan(
                        name=name,
                        kind="function",
                        exported=exported,
                        signature=sig,
                        sig_hash=_short_hash(sig),
                        body_hash=_short_hash(norm_body),
                        start_line=tokens[start_i].line,
                        end_line=tokens[end_i].line,
                        contract_hash=ch,
                        contract_summary=csum,
                        normalized_body=norm_body,
                    )
                )
            defined.add(name)
            i = end_i + 1
            continue

        # 2. Class declaration (+ methods)
        if kw == "class" and i + 1 < n and tokens[i + 1].kind == "ident":
            name = tokens[i + 1].value
            k = i + 2
            while k < n and tokens[k].value != "{":
                if tokens[k].value == "<":
                    k = _find_matching_angle(tokens, k) + 1
                else:
                    k += 1
            if k < n and tokens[k].value == "{":
                end_i = _find_matching(tokens, k, "{", "}")
                sig = _join_tokens(tokens, start_i, k - 1)
                norm_body = _join_tokens(tokens, start_i, end_i)
                ch, csum = _extract_contract_info(norm_body)
                symbols.append(
                    TsSymbolSpan(
                        name=name,
                        kind="class",
                        exported=exported,
                        signature=sig,
                        sig_hash=_short_hash(sig),
                        body_hash=_short_hash(norm_body),
                        start_line=tokens[start_i].line,
                        end_line=tokens[end_i].line,
                        contract_hash=ch,
                        contract_summary=csum,
                        normalized_body=norm_body,
                    )
                )
                defined.add(name)
                for m in _extract_class_methods(tokens, name, exported, k, end_i):
                    symbols.append(m)
                    defined.add(m.name)
                i = end_i + 1
                continue

        # 3. Interface / Enum declaration
        if kw in ("interface", "enum") and i + 1 < n and tokens[i + 1].kind == "ident":
            name = tokens[i + 1].value
            k = i + 2
            while k < n and tokens[k].value != "{":
                if tokens[k].value == "<":
                    k = _find_matching_angle(tokens, k) + 1
                else:
                    k += 1
            if k < n and tokens[k].value == "{":
                end_i = _find_matching(tokens, k, "{", "}")
                norm_body = _join_tokens(tokens, start_i, end_i)
                symbols.append(
                    TsSymbolSpan(
                        name=name,
                        kind=kw,
                        exported=exported,
                        signature=norm_body,
                        sig_hash=_short_hash(norm_body),
                        body_hash=_short_hash(norm_body),
                        start_line=tokens[start_i].line,
                        end_line=tokens[end_i].line,
                        normalized_body=norm_body,
                    )
                )
                defined.add(name)
                i = end_i + 1
                continue

        # 4. Type alias: `export type Foo<T> = ...;`
        if kw == "type" and i + 1 < n and tokens[i + 1].kind == "ident":
            name = tokens[i + 1].value
            end_i = _find_statement_end(tokens, i + 2)
            norm_body = _join_tokens(tokens, start_i, end_i)
            symbols.append(
                TsSymbolSpan(
                    name=name,
                    kind="type",
                    exported=exported,
                    signature=norm_body,
                    sig_hash=_short_hash(norm_body),
                    body_hash=_short_hash(norm_body),
                    start_line=tokens[start_i].line,
                    end_line=tokens[end_i].line,
                    normalized_body=norm_body,
                )
            )
            defined.add(name)
            i = end_i + 1
            continue

        # 5. Const declaration (arrow function or exported constant)
        if kw == "const" and i + 1 < n and tokens[i + 1].kind == "ident":
            if i + 2 < n and tokens[i + 2].value == "enum":
                i += 1
                continue
            name = tokens[i + 1].value
            end_i = _find_statement_end(tokens, i + 2)
            arrow_idx = None
            depth_p = depth_b = 0
            seen_eq = False
            for k in range(i + 2, end_i + 1):
                tv = tokens[k].value
                if tv == "(":
                    depth_p += 1
                elif tv == ")":
                    depth_p = max(0, depth_p - 1)
                elif tv == "{":
                    depth_b += 1
                elif tv == "}":
                    depth_b = max(0, depth_b - 1)
                elif tv == "=" and depth_p == 0 and depth_b == 0 and not seen_eq:
                    seen_eq = True
                elif tv == "=>" and seen_eq and depth_p == 0 and depth_b == 0:
                    arrow_idx = k
                    break
            norm_body = _join_tokens(tokens, start_i, end_i)
            if arrow_idx is not None:
                sig = _join_tokens(tokens, start_i, arrow_idx)
                ch, csum = _extract_contract_info(norm_body)
                symbols.append(
                    TsSymbolSpan(
                        name=name,
                        kind="arrow_function",
                        exported=exported,
                        signature=sig,
                        sig_hash=_short_hash(sig),
                        body_hash=_short_hash(norm_body),
                        start_line=tokens[start_i].line,
                        end_line=tokens[end_i].line,
                        contract_hash=ch,
                        contract_summary=csum,
                        normalized_body=norm_body,
                    )
                )
                defined.add(name)
            elif exported:
                symbols.append(
                    TsSymbolSpan(
                        name=name,
                        kind="const",
                        exported=True,
                        signature=norm_body[:160],
                        sig_hash=_short_hash(norm_body),
                        body_hash=_short_hash(norm_body),
                        start_line=tokens[start_i].line,
                        end_line=tokens[end_i].line,
                        normalized_body=norm_body,
                    )
                )
                defined.add(name)
            i = end_i + 1
            continue

        i += 1

    # Retain up to 2048 identifier references (prioritizing identifiers in
    # `import ... from` clauses) so medium/large real-world TS files do not
    # silently drop imported symbols past the first 128 alphabetically sorted
    # names. Skip side-effect imports (`import "./x"`), dynamic `import(...)`,
    # and `import.meta`.
    imported_refs: set[str] = set()
    j = 0
    while j < n:
        if tokens[j].kind == "ident" and tokens[j].value == "import":
            if j + 1 >= n:
                break
            nxt = tokens[j + 1]
            if nxt.kind == "string" or (nxt.kind == "punct" and nxt.value in ("(", ".")):
                j += 2
                continue
            stmt_end = j + 1
            clause_idents: list[str] = []
            saw_from = False
            while stmt_end < n:
                tk = tokens[stmt_end]
                if tk.kind == "punct" and tk.value == ";":
                    break
                if tk.kind == "string":
                    break
                if tk.kind == "ident" and tk.value == "from":
                    saw_from = True
                    break
                if (
                    tk.kind == "ident"
                    and len(tk.value) >= 3
                    and tk.value not in _TS_STOP_WORDS
                    and tk.value not in defined
                ):
                    clause_idents.append(tk.value)
                stmt_end += 1
            if saw_from:
                imported_refs.update(clause_idents)
            j = stmt_end + 1
            continue
        j += 1

    all_refs = {
        tok.value
        for tok in tokens
        if tok.kind == "ident"
        and len(tok.value) >= 3
        and tok.value not in _TS_STOP_WORDS
        and tok.value not in defined
    }
    ordered_imports = sorted(imported_refs)
    remaining_refs = sorted(all_refs - imported_refs)
    refs = (ordered_imports + remaining_refs)[:2048]
    api_lines = sorted(
        f"{s.kind}:{s.name}:{s.sig_hash}" for s in symbols if s.exported
    )
    if not api_lines and symbols:
        api_lines = sorted(f"{s.kind}:{s.name}:{s.sig_hash}" for s in symbols)
    stripped = _tokens_to_stripped(tokens)
    return TsFileSurface(
        path=path,
        api_hash=_short_hash("\n".join(api_lines)) if api_lines else _short_hash(stripped),
        body_hash=_short_hash(stripped),
        symbols=tuple(symbols),
        references=tuple(refs),
    )
