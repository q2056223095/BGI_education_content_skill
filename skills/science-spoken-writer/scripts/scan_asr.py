#!/usr/bin/env python3
"""Locate Chinese ASR review candidates without changing the input."""

import argparse
import bisect
import csv
import json
import re
import sys
from dataclasses import dataclass
from pathlib import Path


RULES_PATH = Path(__file__).resolve().parents[1] / "references" / "asr-candidates.tsv"
TIMING = re.compile(
    r"^(?:\d{2,}:)?\d{2}:\d{2}[.,]\d{3}\s+-->\s+"
    r"(?:\d{2,}:)?\d{2}:\d{2}[.,]\d{3}(?:\s+.*)?$"
)
MARKUP = re.compile(r"</?(?:[A-Za-z][^<>]*|\d{2}:[^<>]*?)>|\{\\[^{}]*\}")


@dataclass
class Fragment:
    line: int
    text: str
    columns: list

    def column(self, offset):
        return self.columns[offset] if self.columns else offset + 1


def compile_rules():
    """Match complete variants before shorter components of the same variant."""
    with RULES_PATH.open(encoding="utf-8", newline="") as rules_file:
        rules = list(csv.DictReader(rules_file, delimiter="\t"))
    rules.sort(key=lambda rule: (rule["kind"] != "literal", -len(rule["pattern"])))
    expressions = []
    for index, rule in enumerate(rules):
        rule["id"] = "rule_{}".format(index)
        rule["anchors"] = [anchor for anchor in rule["anchors"].split("|") if anchor]
        pattern = rule["pattern"]
        if rule["kind"] == "literal":
            pattern = re.escape(pattern)
            if pattern.isascii():
                pattern = r"(?<![a-zA-Z0-9])" + pattern + r"(?![a-zA-Z0-9])"
        expressions.append("(?P<{}>{})".format(rule["id"], pattern))
    return re.compile("|".join(expressions)), {rule["id"]: rule for rule in rules}


def blocks(lines):
    block = []
    for line_number, line in enumerate(lines, 1):
        line = line.rstrip("\r\n")
        if line.strip():
            block.append((line_number, line))
        elif block:
            yield block
            block = []
    if block:
        yield block


def visible_fragment(line_number, line, subtitle):
    stripped = line.strip()
    left = len(line) - len(line.lstrip())
    if not subtitle:
        return Fragment(line_number, stripped, list(range(left + 1, left + len(stripped) + 1)))
    parts = []
    columns = []
    cursor = 0
    for markup in MARKUP.finditer(stripped):
        parts.append(stripped[cursor:markup.start()])
        columns.extend(range(left + cursor + 1, left + markup.start() + 1))
        cursor = markup.end()
    parts.append(stripped[cursor:])
    columns.extend(range(left + cursor + 1, left + len(stripped) + 1))
    return Fragment(line_number, "".join(parts), columns)


def segments(lines, subtitle):
    for block in blocks(lines):
        if subtitle:
            header = block[0][1].strip()
            if header.split(maxsplit=1)[0] in {"WEBVTT", "NOTE", "STYLE", "REGION"}:
                continue
            for row in range(min(2, len(block))):
                if TIMING.fullmatch(block[row][1].strip()):
                    block = block[row + 1:]
                    break
            else:
                continue
        fragments = [visible_fragment(line_number, line, subtitle) for line_number, line in block]
        fragments = [fragment for fragment in fragments if fragment.text]
        if fragments:
            yield fragments


def find_candidates(lines, source, subtitle, radius, matcher, rules):
    for fragments in segments(lines, subtitle):
        offsets = []
        end = 0
        for fragment in fragments:
            offsets.append(end)
            end += len(fragment.text)
        segment = "".join(fragment.text for fragment in fragments)
        for match in matcher.finditer(segment):
            rule = rules[match.lastgroup]
            start, stop = match.span()
            first = bisect.bisect_right(offsets, start) - 1
            last = bisect.bisect_right(offsets, stop - 1) - 1
            before = segment[max(0, start - radius):start]
            after = segment[stop:stop + radius]
            yield {
                "file": source,
                "line": fragments[first].line,
                "column": fragments[first].column(start - offsets[first]),
                "end_line": fragments[last].line,
                "end_column": fragments[last].column(stop - 1 - offsets[last]),
                "match": match.group(),
                "action": rule["action"],
                "suggestion": rule["suggestion"],
                "context_hit": any(anchor in before or anchor in after for anchor in rule["anchors"]),
                "context": before + match.group() + after,
            }


def positive_int(value):
    parsed = int(value)
    if parsed < 1:
        raise argparse.ArgumentTypeError("must be at least 1")
    return parsed


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("files", nargs="+", help="UTF-8 text, SRT, VTT, or - for plain text stdin")
    parser.add_argument("--context", type=positive_int, default=24, help="characters on each side")
    parser.add_argument("--limit", type=positive_int, help="maximum candidates per input")
    args = parser.parse_args()
    if args.files.count("-") > 1:
        parser.error("stdin can only be read once")

    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    matcher, rules = compile_rules()

    def emit(lines, source, subtitle):
        candidates = find_candidates(lines, source, subtitle, args.context, matcher, rules)
        for count, candidate in enumerate(candidates, 1):
            print(json.dumps(candidate, ensure_ascii=False))
            if count == args.limit:
                break

    failed = False
    for filename in args.files:
        try:
            if filename == "-":
                import io
                lines = io.TextIOWrapper(sys.stdin.buffer, encoding="utf-8-sig")
                emit(lines, "<stdin>", False)
                continue
            path = Path(filename)
            with path.open(encoding="utf-8-sig") as lines:
                emit(lines, filename, path.suffix.lower() in {".srt", ".vtt"})
        except (OSError, UnicodeError) as error:
            print("{}: {}".format(filename, error), file=sys.stderr)
            failed = True
    return int(failed)


if __name__ == "__main__":
    raise SystemExit(main())
