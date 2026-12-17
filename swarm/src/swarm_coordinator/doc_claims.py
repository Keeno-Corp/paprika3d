"""Extract source-backed quantitative claims from assigned documentation."""

import argparse
import json
from pathlib import Path
import re


_QUANTITY = re.compile(r"(?<![\w.])[0-9]+(?:[,.][0-9]+)*(?!\w|[,.][0-9])")
_MEASUREMENT = re.compile(
    rf"{_QUANTITY.pattern}(?:\s*%|\s+(?:[KMGT]i?B|bytes?|bits?|milliseconds?|seconds?|"
    r"minutes?|hours?|days?|percent|times)\b)", re.IGNORECASE,
)
_BOUND = re.compile(
    r"\b(?:defaults?|limits?|caps?|thresholds?|minimum|maximum|at most|at least|"
    r"up to|bounds?|reserves?|retains?|holds?|keeps?|exceeds?|reaches?|smaller than|"
    r"larger than|fewer than|more than|fixed|capacity|size[ds]?|buffers?|enough)\b",
    re.IGNORECASE,
)
_SENTENCE_BREAK = re.compile(r"(?<=[.!?])\s+(?=[A-Z`*])")
_PARAGRAPH_BREAK = re.compile(r"\n[ \t]*\n")
_DIRECTIVE = re.compile(r"^(?P<indent> *)\.\.\s+(?P<name>[\w-]+)::")
_NON_PROSE = {
    "code", "code-block", "sourcecode", "doctest", "testcode", "testoutput",
    "testsetup", "testcleanup", "literalinclude",
}
_MAX_FILE_BYTES = 2_000_000


def _paragraphs(source):
    lines = []
    literal_indent = None
    for line in source.splitlines():
        if not line.strip():
            lines.append("")
            continue
        indent = len(line) - len(line.lstrip())
        if literal_indent is not None:
            if indent > literal_indent:
                continue
            literal_indent = None
        if directive := _DIRECTIVE.match(line):
            if directive["name"] in _NON_PROSE:
                literal_indent = indent
            lines.append("")
        elif line.rstrip().endswith("::"):
            literal_indent = indent
            lines.extend((line, ""))
        elif line.lstrip().startswith((".. ", ">>> ", "... ")):
            lines.append("")
        else:
            lines.append(line)
    return _PARAGRAPH_BREAK.split("\n".join(lines))


def quantitative_doc_claims(root: Path, paths: list[str]):
    """Yield exact source sentences (whitespace normalized) from listed RST files."""
    root = root.resolve()
    seen = set()
    for item in paths:
        rel = Path(item.strip())
        if rel.is_absolute() or ".." in rel.parts or rel.suffix != ".rst":
            continue
        try:
            path = (root / rel).resolve()
            if not path.is_relative_to(root) or not path.is_file():
                continue
            with path.open("rb") as stream:
                raw = stream.read(_MAX_FILE_BYTES + 1)
            if len(raw) > _MAX_FILE_BYTES:
                continue
            source = raw.decode("utf-8")
        except (OSError, UnicodeError, RuntimeError):
            continue
        for paragraph in _paragraphs(source):
            for sentence in _SENTENCE_BREAK.split(" ".join(paragraph.split())):
                if not 20 <= len(sentence) <= 512:
                    continue
                if not (_MEASUREMENT.search(sentence) or
                        (_BOUND.search(sentence) and _QUANTITY.search(sentence))):
                    continue
                key = rel.as_posix(), sentence
                if key not in seen:
                    seen.add(key)
                    yield {"paths": [key[0]], "claim": sentence}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--manifest", type=Path, required=True)
    args = parser.parse_args(argv)
    for claim in quantitative_doc_claims(args.root, args.manifest.read_text(encoding="utf-8").splitlines()):
        print(json.dumps(claim, ensure_ascii=False))


if __name__ == "__main__":
    main()
