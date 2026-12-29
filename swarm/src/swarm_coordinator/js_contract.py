"""Extract bounded public JS/ESM interfaces without running a JS parser."""

from __future__ import annotations

import hashlib
import json
import os
from functools import lru_cache
from pathlib import Path
import re
import shutil
import subprocess

from swarm_coordinator.py_contract import _CLAIM_LIMIT, _contract_claims_for_dedupe

JS_SUFFIXES = (".ts", ".tsx", ".mts", ".cts", ".js", ".jsx", ".mjs", ".cjs", ".d.ts")
JS_IDENTIFIER = r"[A-Za-z_$][\w$]*"
JS_PROPOSAL_CALL_LIMIT = 64
JS_PROPOSAL_CALL_BYTES = 32_768
_IDENTIFIER = re.compile(JS_IDENTIFIER)
_STRING = r"""(?:"(?:\\[\s\S]|[^"\\])*"|'(?:\\[\s\S]|[^'\\])*'|`(?:\\[\s\S]|[^`\\])*`)"""
_TOKEN = re.compile(rf"(?P<comment>//[^\r\n]*|/\*[\s\S]*?(?:\*/|\Z))|{_STRING}|"
                    rf"{JS_IDENTIFIER}|\d+(?:\.\d+)?|=>|\.\.\.|\+\+|--|[^\s]")
_LINE_BREAK = re.compile(r"[\r\n\u2028\u2029]")
_DIVISION_LEFT = re.compile(rf"(?:{JS_IDENTIFIER}|\d+(?:\.\d+)?)")
_REGEX_PREFIX = {"await", "break", "case", "continue", "debugger", "delete", "do", "else", "in", "instanceof",
                 "of", "return", "throw", "typeof", "void", "yield"}


def js_tokens(source, *, line_breaks=None, offsets=None):
    matches = (m for m in _TOKEN.finditer(source) if not m["comment"])
    if line_breaks is None and offsets is None:
        return [m[0] for m in matches]
    tokens, previous_end = [], 0
    for match in matches:
        if line_breaks is not None and _LINE_BREAK.search(source, previous_end, match.start()):
            line_breaks.add(len(tokens))
        if offsets is not None:
            offsets.append(match.start())
        tokens.append(match[0])
        previous_end = match.end()
    return tokens


def _typescript_module() -> str | None:
    if env_path := os.environ.get("SWARM_TYPESCRIPT_JS", "").strip():
        module = Path(env_path)
        if module.is_file():
            return str(module)
    if compiler := shutil.which("tsc"):
        module = Path(compiler).resolve().parent.parent / "lib" / "typescript.js"
        if module.is_file():
            return str(module)
    return None


_STRUCTURAL_SCAN = r"""
const fs = require("node:fs");
const {createHash} = require("node:crypto");
const ts = require(process.argv[1]);
const {source, typescript, jsx} = JSON.parse(fs.readFileSync(0, "utf8"));
const file = typescript ? (jsx ? "/module.tsx" : "/module.ts") : "/module.js";
const ast = ts.createSourceFile(file, source, ts.ScriptTarget.Latest, true);
if (ast.parseDiagnostics.length) process.exit(1);
const program = ts.createProgram([file], {noResolve: true, noLib: true, allowJs: true, types: []}, {
    getSourceFile: name => name === file ? ast : undefined,
    getDefaultLibFileName: () => "",
    writeFile: () => {},
    getCurrentDirectory: () => "/",
    getCanonicalFileName: name => name,
    useCaseSensitiveFileNames: () => true,
    getNewLine: () => "\n",
    fileExists: name => name === file,
    readFile: name => name === file ? source : undefined,
});
const checker = program.getTypeChecker();
const edits = [], calls = [], writes = new Set(), genericFunctions = new Set();
function opaque(node) {
    const quote = String.fromCharCode(96);
    const hash = createHash("sha256").update(node.getText(ast), "utf16le").digest("hex");
    return quote + hash + quote;
}
function edit(start, end, replacement) {
    edits.push([start, end, replacement]);
}
function namedImport(node) {
    const decls = ts.isIdentifier(node) && checker.getSymbolAtLocation(node)?.declarations;
    return decls?.length === 1 && ts.isImportSpecifier(decls[0]) &&
        !decls[0].isTypeOnly && !decls[0].parent.parent.isTypeOnly;
}
function importedConstructor(node) {
    return ts.isNewExpression(node) && !node.typeArguments && namedImport(node.expression);
}
function importedInstance(node) {
    const decls = ts.isIdentifier(node) && checker.getSymbolAtLocation(node)?.declarations;
    if (decls?.length !== 1 || !ts.isVariableDeclaration(decls[0])) return;
    const init = decls[0].initializer;
    if (init && importedConstructor(init)) return init.expression.text;
}
function recordWrite(node) {
    if (ts.isIdentifier(node)) {
        writes.add(node.text);
    } else if (ts.isPropertyAccessExpression(node) || ts.isElementAccessExpression(node) ||
               ts.isParenthesizedExpression(node) || ts.isAsExpression(node) ||
               ts.isTypeAssertionExpression(node) || ts.isNonNullExpression(node) ||
               ts.isSpreadElement(node) || ts.isSpreadAssignment(node)) {
        recordWrite(node.expression);
    } else if (ts.isArrayLiteralExpression(node)) {
        node.elements.forEach(recordWrite);
    } else if (ts.isObjectLiteralExpression(node)) {
        for (const p of node.properties) {
            if (ts.isPropertyAssignment(p)) recordWrite(p.initializer);
            else if (ts.isShorthandPropertyAssignment(p)) recordWrite(p.name);
            else if (ts.isSpreadAssignment(p)) recordWrite(p);
        }
    } else if (ts.isBinaryExpression(node) && node.operatorToken.kind === ts.SyntaxKind.EqualsToken) {
        recordWrite(node.left);
    }
}
function visit(node) {
    if (ts.isJsxElement(node) || ts.isJsxFragment(node) || ts.isJsxSelfClosingElement(node) ||
        ts.isModuleDeclaration(node) || ts.isImportEqualsDeclaration(node) ||
        ts.isWithStatement(node)) process.exit(1);

    if (ts.isBinaryExpression(node) && node.operatorToken.kind >= ts.SyntaxKind.FirstAssignment &&
        node.operatorToken.kind <= ts.SyntaxKind.LastAssignment) {
        recordWrite(node.left);
    } else if (ts.isDeleteExpression(node)) {
        recordWrite(node.expression);
    } else if ((ts.isPrefixUnaryExpression(node) || ts.isPostfixUnaryExpression(node)) &&
               (node.operator === ts.SyntaxKind.PlusPlusToken || node.operator === ts.SyntaxKind.MinusMinusToken)) {
        recordWrite(node.operand);
    } else if ((ts.isForInStatement(node) || ts.isForOfStatement(node)) &&
               !ts.isVariableDeclarationList(node.initializer)) {
        recordWrite(node.initializer);
    }

    if (ts.isCallExpression(node) || ts.isNewExpression(node)) {
        const e = node.expression;
        if (ts.isIdentifier(e) && e.text === "eval") process.exit(1);
        if (!node.questionDotToken && !node.typeArguments && namedImport(e)) {
            calls.push([e.getStart(ast), e.text]);
        } else if (ts.isCallExpression(node) && ts.isPropertyAccessExpression(e)) {
            if (!node.questionDotToken && !node.typeArguments && !e.questionDotToken) {
                if (namedImport(e.expression)) calls.push([e.name.getStart(ast), e.expression.text]);
                if (importedConstructor(e.expression)) {
                    calls.push([e.name.getStart(ast), e.expression.expression.text]);
                }
                const owner = importedInstance(e.expression);
                if (owner) calls.push([e.name.getStart(ast), owner, e.expression.text]);
            }
            if (ts.isIdentifier(e.expression) && ["Object", "Reflect"].includes(e.expression.text) &&
                ["assign", "defineProperty", "defineProperties", "set", "setPrototypeOf", "deleteProperty"]
                    .includes(e.name.text) && node.arguments.length) {
                recordWrite(node.arguments[0]);
            }
        }
    }
    if (ts.isRegularExpressionLiteral(node) || ts.isNoSubstitutionTemplateLiteral(node)) {
        edit(node.getStart(ast), node.end, opaque(node));
        return;
    }
    if (ts.isTemplateExpression(node)) {
        edit(node.head.getStart(ast), node.head.end, "(" + opaque(node.head) + ",(");
        for (const span of node.templateSpans) {
            visit(span.expression);
            edit(span.literal.getStart(ast), span.literal.end,
                ")," + opaque(span.literal) + (ts.isTemplateTail(span.literal) ? ")" : ",("));
        }
        return;
    }

    // Type parameters and arguments never add runtime arguments or bindings.
    const children = node.typeParameters || node.typeArguments ? node.getChildren(ast) : [];
    const erased = [];
    if (node.typeParameters && ts.isFunctionDeclaration(node) && node.name) {
        genericFunctions.add(node.name.text);
    } else if (node.typeParameters && ts.isArrowFunction(node) &&
               ts.isVariableDeclaration(node.parent) && ts.isIdentifier(node.parent.name)) {
        genericFunctions.add(node.parent.name.text);
    }
    for (const group of [node.typeParameters, node.typeArguments]) {
        if (!group) continue;
        const i = children.findIndex(c => c.kind === ts.SyntaxKind.SyntaxList &&
            c.pos === group.pos && c.end === group.end);
        if (i < 1 || children[i - 1].kind !== ts.SyntaxKind.LessThanToken ||
            children[i + 1]?.kind !== ts.SyntaxKind.GreaterThanToken) process.exit(1);
        edit(children[i - 1].getStart(ast), children[i + 1].end, " ");
        erased.push(...group);
    }
    if (ts.isFunctionLike(node) && node.type) {
        edit(node.type.getStart(ast), node.type.end, "unknown");
        erased.push(node.type);
    }
    ts.forEachChild(node, child => { if (!erased.includes(child)) visit(child); });
}
visit(ast);
edits.sort((a, b) => a[0] - b[0]);
let normalized = "", cursor = 0;
const positions = new Set();
const anchors = [...new Set(calls.filter(([, ...bindings]) => bindings.every(name => !writes.has(name)))
    .map(([at]) => at))]
    .sort((a, b) => a - b);
let i = 0;
function copy(end) {
    while (i < anchors.length && anchors[i] < end) {
        if (anchors[i] >= cursor) positions.add(normalized.length + anchors[i] - cursor);
        i++;
    }
    normalized += source.slice(cursor, end);
    cursor = end;
}
for (const [start, end, replacement] of edits) {
    if (start < cursor) process.exit(1);
    copy(start);
    normalized += replacement;
    cursor = end;
}
copy(source.length);
// JS offsets are UTF-16; Python's lexer indexes Unicode code points.
const offsets = [];
let index = 0, offset = 0;
for (const c of normalized) {
    if (positions.has(index)) offsets.push(offset);
    index += c.length;
    offset++;
}
process.stdout.write(JSON.stringify([normalized, offsets, [...writes], [...genericFunctions]]));
"""


@lru_cache(maxsize=32)
def _parsed_structural_source(node, compiler, source, typescript, jsx):
    try:
        result = subprocess.run(
            [node, "-e", _STRUCTURAL_SCAN, compiler],
            input=json.dumps({"source": source, "typescript": typescript, "jsx": jsx}),
            encoding="utf-8", capture_output=True, timeout=5, check=False,
        )
        if result.returncode == 0:
            normalized, offsets, writes, generics = json.loads(result.stdout)
            return normalized, frozenset(offsets), frozenset(writes), frozenset(generics)
    except (OSError, ValueError, subprocess.SubprocessError):
        pass
    return None


def js_structural_tokens(source, path, *, line_breaks=None, written_names=None, generic_functions=None):
    """Tokenize the simple subset locally; ask the existing TS parser about ambiguous syntax."""
    if source is None or len(source) > 512_000:
        return None, None
    tokens = js_tokens(source, line_breaks=line_breaks)
    typescript = path.endswith((".ts", ".tsx"))
    requires_parser = any(
        token.startswith("\x60")
        or typescript and (token in {"<", "namespace", "module", "\\"}
                           or token == "import" and tokens[i + 2:i + 3] == ["="])
        for i, token in enumerate(tokens)
    )
    if not requires_parser and "/" not in tokens:
        return tokens, None
    if (node := shutil.which("node")) and (compiler := _typescript_module()):
        if parsed := _parsed_structural_source(node, compiler, source, typescript, path.endswith(".tsx")):
            normalized, anchors, writes, generics = parsed
            offsets = []
            if line_breaks is not None:
                line_breaks.clear()
            tokens = js_tokens(normalized, line_breaks=line_breaks, offsets=offsets)
            if "\\" not in tokens:
                if written_names is not None:
                    written_names.update(writes)
                if generic_functions is not None:
                    generic_functions.update(generics)
                return tokens, {i for i, offset in enumerate(offsets) if offset in anchors}
    elif not requires_parser and all(
        token != "/" or i and _DIVISION_LEFT.fullmatch(tokens[i - 1]) and tokens[i - 1] not in _REGEX_PREFIX
        for i, token in enumerate(tokens)
    ):
        return tokens, None
    return None, None


def _pairs(tokens):
    opens, pairs = [], {}
    for i, token in enumerate(tokens):
        if token in ("(", "{", "["):
            opens.append((i, token))
        elif token in (")", "}", "]"):
            if opens and opens[-1][1] == {")": "(", "}": "{", "]": "["}[token]:
                start, _ = opens.pop()
                pairs[start] = i
            else:
                opens.clear()
    return pairs


def _segment_starts(tokens, pairs, start, end):
    while start < end:
        stop = start
        while stop < end and tokens[stop] != ",":
            stop = pairs.get(stop, stop) + 1
        yield tokens[start:stop], start
        start = stop + 1


def _segments(tokens, pairs, start, end):
    for part, _ in _segment_starts(tokens, pairs, start, end):
        yield part


def js_foreign_specifier_indexes(tokens, pairs=None):
    """Indexes of `X` in `import { X as Y }` / `export { X as Y } from`: names of another module's export.

    `X` there binds nothing locally, so it never refers to a same-named local declaration.
    """
    pairs = _pairs(tokens) if pairs is None else pairs
    foreign = set()
    for i, token in enumerate(tokens):
        if token not in ("import", "export") or tokens[i - 1:i] == ["."]:
            continue
        brace = i + 1
        if tokens[brace:brace + 1] == ["type"]:
            brace += 1
        if token == "import" and _IDENTIFIER.fullmatch(tokens[brace] if brace < len(tokens) else "") \
                and tokens[brace + 1:brace + 2] == [","]:
            brace += 2
        close = pairs.get(brace)
        if tokens[brace:brace + 1] != ["{"] or close is None or tokens[close + 1:close + 2] != ["from"]:
            continue
        for part, start in _segment_starts(tokens, pairs, brace + 1, close):
            if part[:1] == ["type"] and len(part) in (2, 4):
                part, start = part[1:], start + 1
            if (len(part) == 3 and part[1] == "as" and part[0] != part[2]
                    and _IDENTIFIER.fullmatch(part[0]) and _IDENTIFIER.fullmatch(part[2])):
                foreign.add(start)
    return foreign


def js_local_symbol_count(tokens, symbol):
    """Count `symbol` tokens, skipping another module's export names in aliased import/re-export clauses."""
    foreign = js_foreign_specifier_indexes(tokens)
    return sum(1 for i, token in enumerate(tokens) if token == symbol and i not in foreign)


def _object_keys(tokens, pairs, start):
    if start not in pairs or tokens[start] != "{":
        return ()
    keys = []
    for part in _segments(tokens, pairs, start + 1, pairs[start]):
        if not part:
            continue
        key = part[0]
        if key.startswith(("'", '"')) and len(part) > 1 and part[1] == ":":
            key = key[1:-1]
        if _IDENTIFIER.fullmatch(key) and (len(part) == 1 or part[1] in (":", "(")):
            keys.append(key)
    return keys


def _return_keys(tokens, pairs, start):
    if tokens[start:start + 1] != ["{"] or start not in pairs:
        return ()
    keys = []
    end = pairs[start]
    i = start + 1
    while i < end:
        if tokens[i] == "return":
            obj = i + 2 if tokens[i + 1] == "(" else i + 1
            keys.extend(_object_keys(tokens, pairs, obj))
        elif tokens[i] in ("function", "=>"):
            body = i + 1
            if tokens[i] == "function":
                while body < end and tokens[body] not in ("(", "{", ";"):
                    body += 1
                body = pairs.get(body, body) + 1
            if tokens[body:body + 1] == ["{"]:
                i = pairs.get(body, body)
        i += 1
    return keys


def _parameters(tokens, pairs, start):
    if tokens[start:start + 1] != ["("] or start not in pairs:
        return None
    parts = _segments(tokens, pairs, start + 1, pairs[start])
    return ", ".join("".join(
        (" " if i and re.search(r"[\w$]$", part[i - 1]) and re.match(r"[\w$]", tok) else "") + tok
        for i, tok in enumerate(part)
    ) for part in parts)


def _function_definition(tokens, pairs, params, body):
    parameter_keys = {}
    params_tokens = js_tokens(params)
    named = {part[0] for part in _segments(params_tokens, _pairs(params_tokens), 0, len(params_tokens))
             if len(part) == 1 and _IDENTIFIER.fullmatch(part[0])}
    if tokens[body] == "{" and body in pairs:
        start = body + 1
        while start < pairs[body] and tokens[start] in ("const", "let", "var") and tokens[start + 1] == "{":
            pattern = start + 1
            end = pairs.get(pattern, pattern)
            if (tokens[end + 1] != "=" or tokens[end + 2] not in named
                    or tokens[end + 3] not in (";", "}", "return", ",")):
                break
            keys = parameter_keys.setdefault(tokens[end + 2], set())
            for part in _segments(tokens, pairs, pattern + 1, end):
                if part and _IDENTIFIER.fullmatch(part[0]) and (len(part) == 1 or part[1] in (":", "=")):
                    keys.add(part[0])
                elif len(part) > 1 and part[1] == ":" and part[0].startswith(('"', "'")):
                    keys.add(part[0])
            if tokens[end + 3] != ";":
                break
            start = end + 4
    return "function", f"({params})", _return_keys(tokens, pairs, body), parameter_keys


def _definition(tokens, pairs, start):
    """Return kind, signature suffix and keys for a declaration or initializer."""
    if tokens[start] == "async":
        start += 1
    token = tokens[start]
    if token == "class":
        return "class", "", (), {}
    if token == "function":
        param = start + 1
        if tokens[param] == "*":
            param += 1
        if _IDENTIFIER.fullmatch(tokens[param]):
            param += 1
        if (params := _parameters(tokens, pairs, param)) is not None:
            body = pairs[param] + 1
            # A TypeScript return annotation can precede the body.
            if tokens[body] == ":":
                body += 1
                while _IDENTIFIER.fullmatch(tokens[body]) or tokens[body] in (".", "[", "|", "<", ">"):
                    body = pairs.get(body, body) + 1
            return _function_definition(tokens, pairs, params, body)
        return None
    if token == "{":
        return ("object", "", _object_keys(tokens, pairs, start), {}) if start in pairs else None
    if token == "(" and (params := _parameters(tokens, pairs, start)) is not None:
        arrow = pairs[start] + 1
    elif _IDENTIFIER.fullmatch(token):
        params, arrow = token, start + 1
    else:
        return None
    if tokens[arrow] == "=>":
        body = arrow + 1
        if tokens[body] == "(":
            return "function", f"({params})", _object_keys(tokens, pairs, body + 1), {}
        return _function_definition(tokens, pairs, params, body)
    return None


def extract_js_contract_surfaces(source, *, focus_symbol="", focus_symbols=(), tokens=None):
    if not source or len(source) > 512_000:
        return []
    tokens = js_tokens(source) if tokens is None else tokens.copy()
    count = len(tokens)
    tokens.extend([""] * 4)
    pairs = _pairs(tokens)
    definitions, exported = {}, {}
    i = 0
    while i < count:
        if i in pairs:
            i = pairs[i] + 1
            continue
        if tokens[i] == "export":
            i += 1
            if tokens[i] == "{":
                close = pairs.get(i, i)
                if tokens[close + 1] != "from":
                    for part in _segments(tokens, pairs, i + 1, close):
                        if len(part) == 1:
                            exported[part[0]] = part[0]
                        elif len(part) == 3 and part[1] == "as":
                            exported[part[2]] = part[0]
                i = close + 1
                continue
            if tokens[i] == "default":
                i += 1
                definition = _definition(tokens, pairs, i)
                if definition:
                    definitions["default"] = definition
                    exported["default"] = "default"
                elif _IDENTIFIER.fullmatch(tokens[i]):
                    exported["default"] = tokens[i]
                continue
            public = True
        else:
            public = False
        start = i + (tokens[i] == "async")
        kind = tokens[start]
        name_at = start + 1 + (tokens[start + 1] == "*" and kind == "function")
        name = tokens[name_at]
        if _IDENTIFIER.fullmatch(name):
            definition = None
            if kind in ("class", "function"):
                definition = _definition(tokens, pairs, i)
            elif kind in ("const", "let", "var"):
                value = name_at + 1
                if tokens[value] == ":":
                    while value < count and tokens[value] not in ("=", ";"):
                        value = pairs.get(value, value) + 1
                if tokens[value] == "=":
                    definition = _definition(tokens, pairs, value + 1)
                    if not definition and value + 1 < count:
                        definition = ("value", "", (), {})
            if definition:
                definitions[name] = definition
                if public:
                    exported[name] = name
        i += 1
    focus = set(focus_symbols)
    if focus_symbol:
        focus.add(focus_symbol.rsplit("::", 1)[-1].split(".")[0])
    return [
        {"symbol": name, "kind": kind, "signature": ("class " if kind == "class" else "") + name + suffix,
         "return_keys": sorted(set(keys)),
         **({"parameter_keys": {param: sorted(names) for param, names in parameter_keys.items() if names}}
            if any(parameter_keys.values()) else {})}
        for name, local in exported.items()
        if local in definitions and (not focus or name in focus or local in focus)
        for kind, suffix, keys, parameter_keys in (definitions[local],)
    ]


def format_js_contract_claim(path, surface):
    line = f"JS_CONTRACT {surface['signature']} ({path})"
    keys = surface["return_keys"]
    suffix = " keys=[" + ", ".join(keys) + "]" if keys else ""
    for param, names in surface.get("parameter_keys", {}).items():
        label = f" {param} input fields: "
        available = _CLAIM_LIMIT - len("js_contract: ") - len(line) - len(label) - len(suffix) - 1
        fields = ", ".join(names)
        if len(fields) <= available:
            line += label + fields + ";"
            continue
        fitted = []
        remaining = available - len("...")
        for name in names:
            remaining -= len(name) + len(", ")
            if remaining < 0:
                break
            fitted.append(name)
        if fitted:
            line += label + ", ".join([*fitted, "..."]) + ";"
        break
    return line + suffix


def _fingerprint(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]


def js_contract_signatures(path, content):
    return {s["symbol"]: _fingerprint(format_js_contract_claim(path, s))
            for s in extract_js_contract_surfaces(content)}


def sync_js_contract_claims(board, agent_id, path, content, *, focus_symbol="", added_text="", snooped_signatures=None):
    if not content or not path.endswith(JS_SUFFIXES):
        return []
    surfaces = extract_js_contract_surfaces(content)
    if snooped_signatures is not None:
        surfaces = [s for s in surfaces if s["symbol"] in snooped_signatures]
    elif focus_symbol or added_text:
        focused = extract_js_contract_surfaces(content, focus_symbol=focus_symbol) if focus_symbol else []
        added = {s["symbol"] for s in extract_js_contract_surfaces(added_text)}
        focused_names = added | {s["symbol"] for s in focused}
        surfaces = [s for s in surfaces if s["symbol"] in focused_names] or surfaces
    existing = _contract_claims_for_dedupe(board, agent_id, "js_contract", path)
    published = []
    for surface in surfaces:
        line = format_js_contract_claim(path, surface)
        symbol = surface["symbol"]
        stored_line = line[:_CLAIM_LIMIT]
        if (stored_line, None) == existing.get(symbol):
            continue
        evidence = f"git_snoop:{snooped_signatures[symbol]}:{symbol}" if snooped_signatures else ""
        board.record_claim(agent_id, "js_contract", line, paths=[path], evidence=evidence,
                           metadata={"js_contract_claim": line} if len(line) <= _CLAIM_LIMIT else None)
        existing[symbol] = (stored_line, None)
        published.append(line)
    return published


def retract_stale_snooped_js_contracts(board, agent_id, root):
    root = Path(root).resolve()
    with board.deterministic.store.tx() as conn:
        claims = conn.execute(
            "SELECT claim_id, paths_json, evidence FROM claims "
            "WHERE topic = 'js_contract' AND agent_id = ? AND retracted_by = '' "
            "AND evidence GLOB 'git_snoop:*'", (agent_id,),
        ).fetchall()
    current = {}
    for claim_id, paths_json, evidence in claims:
        _, _, suffix = evidence.partition(":")
        expected, separator, symbol = suffix.partition(":")
        paths = json.loads(paths_json)
        if not separator or len(paths) != 1:
            continue
        path = paths[0]
        if path not in current:
            file = (root / path).resolve()
            if not file.is_relative_to(root):
                continue
            try:
                current[path] = js_contract_signatures(path, file.read_text(encoding="utf-8", errors="replace"))
            except FileNotFoundError:
                current[path] = {}
            except OSError:
                current[path] = None
        if current[path] is not None and current[path].get(symbol) != expected:
            board.retract_claim(agent_id, claim_id, reason="Git-snooped JS contract no longer current")
