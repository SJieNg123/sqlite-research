"""Recorded rule changes of the merge (notes/costmodel-spec.md section 8) and the cells each one changes.

Data shapes:
  CHANGES  change id -> what rule changed, its evidence, and how to put the old rule back in a
           loaded costmodel module (used to check which change each cell belongs to)
  Cell     one TSV field of a design report that differs from its reference: where it is (output,
           1-based line and column; row key and column header for reading), the reference value
           (old) and the value costmodel.py prints (new)
  CELLS    rule_change_cells.tsv: one row per changed cell with the id of its change

Usage: python3 -I model/rule_changes.py record CHANGE    rewrite CELLS, recording under CHANGE every
                                                         differing cell not listed under another change
       python3 -I model/rule_changes.py markdown CHANGE  the cells of CHANGE as a Markdown table
"""
import contextlib
import io
import os
import sys
from pathlib import Path
from typing import NamedTuple
from unittest import mock

HERE = Path(__file__).resolve().parent
REFERENCE = Path(os.environ.get("COSTMODEL_REFERENCE_DIR", HERE / "reference"))
OUTPUTS = {"r3": "r3_cumulative_model.out", "r2": "r2_block_model.out"}
CELLS = HERE / "rule_change_cells.tsv"
COLUMNS = ("change", "output", "line", "column", "row_key", "column_header", "old", "new")
ABSENT = "(absent)"


def _every_hinted_page_resident(cm):
    return mock.patch.object(cm, "hinted_resident", lambda ranges, cap: frozenset(
        p for start, k in ranges for p in range(start, start + k)))


def _hdr1_fills_the_window(cm):
    as_other_header_read = lambda fill: lambda p, kind: fill(p, "hdr4" if kind == "hdr1" else kind)
    return mock.patch.dict(cm.RULES, {name: rule._replace(fill=as_other_header_read(rule.fill))
                                      for name, rule in cm.RULES.items()})


CHANGES = {
    "first-window": {
        "change": "a hint makes only the first min(k, read_ahead_kb / 4) pages of its range resident",
        "evidence": "prereg/R4-calib-amend5.md; results/2026-12-12-4751e2d-ea5c186d (400/400 samples); "
                    "scratch check in .audit/r4-costmodel.tsv (74cd187)",
        "revert": _every_hinted_page_resident,
    },
    "hdr1-page-1-only": {
        "change": "an hdr1 cold read (page 1 cold, page 2 resident) brings in page 1 only under every page rule",
        "evidence": "prereg/R4-costmodel-hdr1.md",
        "revert": _hdr1_fills_the_window,
    },
}


class Cell(NamedTuple):
    output: str
    line: int
    column: int
    row_key: str
    column_header: str
    old: str
    new: str


def _key_width(header):
    """Leading columns that name a row: those before the first value column, 'x(min/med/max)' or 'M=1'."""
    return next((i for i, h in enumerate(header) if "(" in h or "=" in h), 1)


def cell_differences(output, got, want):
    """Cells whose field differs between two report texts. A table's header is its first line after
    the start, a blank line or a '#' line; a field one side lacks reads ABSENT."""
    got, want = got.split("\n"), want.split("\n")
    cells, header, previous = [], [], ""
    for n in range(max(len(got), len(want))):
        g, w = (v[n].split("\t") if n < len(v) else [] for v in (got, want))
        ref = want[n] if n < len(want) else ""
        if ref and not ref.startswith("#") and (previous == "" or previous.startswith("#")):
            header = w
        previous = ref
        for c in range(max(len(g), len(w))):
            old, new = (v[c] if c < len(v) else ABSENT for v in (w, g))
            if old != new:
                cells.append(Cell(output, n + 1, c + 1, " / ".join(w[:_key_width(header)]),
                                  header[c] if c < len(header) else "", old, new))
    return cells


def with_old_values(got, cells):
    """The report text with every listed cell put back to its old value."""
    lines = [l.split("\t") for l in got.split("\n")]
    for c in cells:
        lines[c.line - 1][c.column - 1] = c.old
    return "\n".join("\t".join(l) for l in lines)


def listed_cells():
    """{change id: [Cell]} as recorded in CELLS."""
    listed = {}
    for line in CELLS.read_text().splitlines()[1:]:
        f = dict(zip(COLUMNS, line.split("\t")))
        listed.setdefault(f["change"], []).append(Cell(f["output"], int(f["line"]), int(f["column"]),
                                                       *(f[k] for k in COLUMNS[4:])))
    return listed


def report(cm, name):
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        cm.REPORTS[name]()
    return out.getvalue()


def current_differences(cm):
    return [c for name, ref in OUTPUTS.items()
            for c in cell_differences(name, report(cm, name), (REFERENCE / ref).read_text())]


def record(cm, change):
    listed = listed_cells()
    others = {c for k, v in listed.items() if k != change for c in v}
    listed[change] = [c for c in current_differences(cm) if c not in others]
    rows = ["\t".join(COLUMNS)] + ["\t".join(map(str, (k, *c))) for k in CHANGES for c in listed.get(k, [])]
    CELLS.write_text("\n".join(rows) + "\n")
    return listed[change]


def markdown(change):
    rows = ["| 輸出 | 行 | 欄 | 列 | 欄名 | 原值 | 新值 |", "|---|---|---|---|---|---|---|"]
    rows += [f"| {c.output} | {c.line} | {c.column} | {c.row_key} | {c.column_header} | {c.old} | {c.new} |"
             for c in listed_cells().get(change, [])]
    return "\n".join(rows)


if __name__ == "__main__":
    if len(sys.argv) != 3 or sys.argv[1] not in ("record", "markdown") or sys.argv[2] not in CHANGES:
        sys.exit(f"usage: python3 -I model/rule_changes.py {{record,markdown}} {{{','.join(CHANGES)}}}")
    if sys.argv[1] == "markdown":
        print(markdown(sys.argv[2]))
    else:
        sys.path.insert(0, str(HERE))
        import costmodel
        print(f"{len(record(costmodel, sys.argv[2]))} cells recorded under {sys.argv[2]}")
