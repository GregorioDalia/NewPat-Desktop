"""Compare selected fields in two local NewPat result tables by explicit identity."""
import argparse
import csv
from decimal import Decimal, InvalidOperation
import hashlib
import json
from pathlib import Path
import re
import sys


def number(raw, label, line, field):
    # Compare the exported decimals directly, including values either side of a cutoff.
    if re.fullmatch(r"[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?", raw):
        try:
            return Decimal(raw)
        except InvalidOperation:
            pass
    raise ValueError(f"{label} line {line}, expected a finite number or NA in {field}")


def rows(path, label, delimiter, keys, numeric, fields, digest):
    def lines(stream):
        for i, raw in enumerate(stream):
            digest.update(raw)
            yield raw.decode("utf-8-sig" if i == 0 else "utf-8")

    with path.open("rb") as stream:
        reader = csv.reader(lines(stream), delimiter=delimiter, strict=True)
        header = next(reader, [])
        if not header or any(not name.strip() for name in header) or len(set(header)) != len(header):
            raise ValueError(f"{label} needs unique, nonempty column names")
        for name in keys + fields:
            if name not in header:
                raise ValueError(f"{label} lacks column {name}")
        for row in reader:
            line = reader.line_num
            if len(row) != len(header):
                raise ValueError(f"{label} line {line}, incorrect column count")
            data = dict(zip(header, row, strict=True))
            key = tuple(data[name] for name in keys)
            if any(not value.strip() or value == "NA" for value in key):
                raise ValueError(f"{label} line {line}, missing key")
            values = {}
            for name in fields:
                raw = data[name]
                if not raw.strip():
                    raise ValueError(f"{label} line {line}, empty {name}")
                if raw == "NA":
                    values[name] = None
                elif name in numeric:
                    values[name] = number(raw, label, line, name)
                else:
                    values[name] = raw
            yield key, line, values


def compare(reference, observed, *, keys, numeric, text, table_format="tsv"):
    fields = numeric + text
    if not keys or not fields or len(set(keys + fields)) != len(keys + fields):
        raise ValueError("Specify unique keys and at least one separate comparison column")
    if reference.samefile(observed):
        raise ValueError("Reference and observed must be separate files")
    delimiter = {"tsv": "\t", "csv": ","}[table_format]
    original, candidate = hashlib.sha256(), hashlib.sha256()
    expected = {}
    for key, line, values in rows(reference, "reference", delimiter, keys, numeric, fields, original):
        if key in expected:
            raise ValueError(f"reference line {line}, duplicate key")
        expected[key] = (line, values)

    counts = {name: {"equal": 0, "different": 0, "both_na": 0} for name in fields}
    seen = set()
    extra = matched = 0
    first_extra = None
    for key, line, values in rows(observed, "observed", delimiter, keys, numeric, fields, candidate):
        if key in seen:
            raise ValueError(f"observed line {line}, duplicate key")
        seen.add(key)
        if key not in expected:
            extra += 1
            first_extra = first_extra or line
            continue
        matched += 1
        source_line, wanted = expected.pop(key)
        for name, result in counts.items():
            if wanted[name] != values[name]:
                result["different"] += 1
                result.setdefault("first_difference", {"reference_line": source_line, "observed_line": line})
            elif values[name] is None:
                result["both_na"] += 1
            else:
                result["equal"] += 1

    if expected or extra or any(c["different"] for c in counts.values()):
        status = "differences"
    elif any(c["equal"] for c in counts.values()):
        status = "equal"
    else:
        status = "no_comparable_values"
    return {
        "schema_version": 1, "comparison": status, "format": table_format,
        "keys": keys, "numeric": numeric, "text": text,
        "reference_sha256": original.hexdigest(), "observed_sha256": candidate.hexdigest(),
        "matched_rows": matched, "missing_rows": len(expected), "extra_rows": extra,
        "first_missing_reference_line": next(iter(expected.values()))[0] if expected else None,
        "first_extra_observed_line": first_extra, "columns": counts,
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("reference", type=Path)
    parser.add_argument("observed", type=Path)
    parser.add_argument("--format", choices=("tsv", "csv"), default="tsv")
    parser.add_argument("--key", nargs="+", action="extend", required=True, help="Unique, literal row identity")
    parser.add_argument("--numeric", nargs="+", action="extend", default=[], help="Exact decimal comparison")
    parser.add_argument("--text", nargs="+", action="extend", default=[], help="Literal comparison")
    args = parser.parse_args(argv)
    try:
        report = compare(args.reference, args.observed, keys=args.key, numeric=args.numeric,
                         text=args.text, table_format=args.format)
    except (OSError, UnicodeError, csv.Error):
        parser.exit(2, "Could not read both tables as well-formed UTF-8 input.\n")
    except ValueError as exc:
        parser.exit(2, f"{exc}\n")
    print(json.dumps(report, indent=2, allow_nan=False))
    return {"equal": 0, "differences": 1, "no_comparable_values": 3}[report["comparison"]]


if __name__ == "__main__":
    sys.exit(main())
