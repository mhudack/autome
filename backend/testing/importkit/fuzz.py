"""Hostile inputs, generated at test time (spec §6.3, §7 R2–R5, F3).

Nothing hostile is committed: every input here is built in a temp dir from
the domain's seed file (a small valid input) each run, so the fixture tree
never holds a zip bomb and the guard never has to make exceptions for one.

Each input says what a correct importer does with it:

  refuse     raise an ImportError subclass (contract.py) — never a bare
             exception, never "ok, 0 records"
  too_large  refuse, within the memory ceiling. TooLarge is the natural
             code; a ratio refusal (MalformedInput) is accepted too, since
             R3 lists the ratio among the size limits
  tolerate   either refuse cleanly or return a result that reconciles

and, for the large ones, a memory ceiling: a streaming reader stays far
below it; one that reads the whole thing into memory does not.

What "correct" means differs by importer, so a domain passes a FuzzPolicy:
a genome upload is one member, a MyFitnessPal zip holds several, so
`zip_two_members` is refused for one and tolerated for the other (N-F1).
The policy can also switch on the CSV record-cap inputs and, given a seed
workbook, the hostile .xlsx ones, and name the refusal codes it expects.
No policy is the HUD-29 behavior, unchanged.
"""

from __future__ import annotations

import io
import os
import re
import struct
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional

from . import synth

MB = 1 << 20
BOMB_BYTES = 160 * MB          # over R3's 64 MB decompressed and 100:1
LONG_LINE_BYTES = 50 * MB      # R4: ≤ 1 KB per line
MEMORY_CEILING = 32 * MB       # peak Python allocation while refusing either


@dataclass
class Hostile:
    name: str
    path: Path
    filename: str            # what ctx.filename says the upload was called
    want: str                # refuse | too_large | tolerate
    container: Optional[str] = None   # gz | zip, for too_large
    memory_ceiling: Optional[int] = None
    escape_names: tuple = ()   # files that must not appear after the parse
    codes: Optional[tuple] = None   # acceptable ImportError.code values on refusal


@dataclass
class FuzzPolicy:
    """How a domain's correct importer treats the hostile inputs.

    want     {input name: refuse | too_large | tolerate} overrides
    codes    {input name: (code, …)} the refusal must carry one of
    exclude  input names that don't apply to this domain
    csv      add the CSV record-cap, number and text inputs (N-F1)
    xlsx     add the hostile-workbook inputs, built from the seed workbook
             named by ImporterSpec.fuzz_xlsx_seed
    xlsx_max_sheets  the importer's sheet cap; `xlsx_too_many_sheets` has
             one more sheet than this
    """
    want: dict = field(default_factory=dict)
    codes: dict = field(default_factory=dict)
    exclude: tuple = ()
    csv: bool = False
    xlsx: bool = False
    xlsx_max_sheets: int = 8


def _sep(line: str) -> str:
    return "\t" if "\t" in line else ","


def _data_lines(text: str) -> list[int]:
    lines = text.split("\n")
    return [i for i, ln in enumerate(lines) if ln.strip() and not ln.startswith("#")]


def hostile_inputs(seed: bytes, workdir: Path, ext: str = ".txt", policy: Optional[FuzzPolicy] = None,
                   xlsx_seed: Optional[bytes] = None) -> list[Hostile]:
    """Build every hostile input under `workdir` (which must be empty)."""
    out = _base_inputs(seed, workdir, ext)
    if policy is None:
        return out
    if policy.csv:
        out += csv_inputs(seed, workdir, ext)
    if policy.xlsx:
        if xlsx_seed is None:
            raise ValueError("FuzzPolicy.xlsx needs a seed workbook (ImporterSpec.fuzz_xlsx_seed)")
        out += xlsx_inputs(xlsx_seed, workdir, max_sheets=policy.xlsx_max_sheets)
    kept = []
    for h in out:
        if h.name in policy.exclude:
            continue
        if h.name in policy.want:
            h.want = policy.want[h.name]
        if h.name in policy.codes:
            h.codes = tuple(policy.codes[h.name])
        kept.append(h)
    return kept


def _base_inputs(seed: bytes, workdir: Path, ext: str) -> list[Hostile]:
    workdir.mkdir(parents=True, exist_ok=True)
    out: list[Hostile] = []
    text = seed.decode("utf-8")
    r = synth.rng(20261010)

    def put(name, data, filename=None, **kw):
        p = workdir / f"{name}{kw.pop('suffix', ext)}"
        p.write_bytes(data)
        out.append(Hostile(name, p, filename or f"upload{p.suffix if p.suffix else ext}", **kw))

    put("empty", b"", want="refuse")
    put("bom_only", b"\xef\xbb\xbf", want="refuse")
    put("binary", bytes(r.getrandbits(8) for _ in range(65536)), want="refuse")
    put("nul_byte", seed[: len(seed) // 2] + b"\x00" + seed[len(seed) // 2:], want="refuse")
    put("utf16", text.encode("utf-16"), want="refuse")
    lines = text.split("\n")
    latin = "\n".join(lines[:1] + ["# caf\xe9 synthetic"] + lines[1:]).encode("latin-1", "replace")
    put("latin1", latin, want="refuse")
    seps = ["\r\n", "\n", "\r"]
    mixed = "".join(ln + seps[i % 3] for i, ln in enumerate(lines[:-1]))
    put("mixed_newlines", mixed.encode(), want="tolerate")
    put("bom_then_valid", b"\xef\xbb\xbf" + seed, want="tolerate")

    data_idx = _data_lines(text)
    if data_idx:
        hostile = list(lines)
        i = data_idx[-1]
        fields = hostile[i].split(_sep(hostile[i]))
        f1 = list(fields)
        f1[0] = "=HYPERLINK(\"http://example.invalid\")"
        f2 = list(fields)
        f2[-1] = "<script>alert(1)</script>"
        hostile.insert(i + 1, _sep(hostile[i]).join(f1))
        hostile.insert(i + 2, _sep(hostile[i]).join(f2))
        put("formula_html_cells", "\n".join(hostile).encode(), want="tolerate")

        # Non-ASCII digits (S1): str.isdigit() and regex \\d accept them and
        # int() then converts or crashes. Each numeric field of one data row
        # rewritten in Arabic-Indic (U+0660…) and in superscript digits.
        arabic = str.maketrans("0123456789", "".join(chr(0x660 + d) for d in range(10)))
        sup = str.maketrans("0123456789", "\u2070\u00b9\u00b2\u00b3\u2074\u2075\u2076\u2077\u2078\u2079")
        sep = _sep(lines[i])
        uni = list(lines)
        for n, table in enumerate((arabic, sup)):
            f = [x.translate(table) if any(ch.isdigit() for ch in x) else x for x in fields]
            uni.insert(i + 1 + n, sep.join(f))
            uni.insert(i + 1 + n, sep.join(fields[:-2] + [fields[-2].translate(table)] + fields[-1:]))
        put("unicode_digits", "\n".join(uni).encode(), want="tolerate")

    # One 50 MB line after the header, streamed to disk.
    p = workdir / f"long_line{ext}"
    with open(p, "wb") as f:
        head_end = data_idx[0] if data_idx else 0
        f.write(("\n".join(lines[:head_end]) + "\n").encode())
        chunk = b"A" * MB
        for _ in range(LONG_LINE_BYTES // MB):
            f.write(chunk)
        f.write(b"\n")
    out.append(Hostile("long_line", p, f"upload{ext}", "refuse", memory_ceiling=MEMORY_CEILING))

    # gzip
    gz = synth.gzip_bytes(seed)
    put("truncated_gzip", gz[: len(gz) // 2], filename=f"upload{ext}.gz", suffix=f"{ext}.gz", want="refuse")
    # Bombs are a valid header and then blank lines, not zeros: a NUL is
    # refused before any size limit is reached, and real rows would measure
    # the parser's per-row cost rather than the decompression budget.
    unit = b"\n" * MB
    head = ("\n".join(lines[:data_idx[0] + 1]) + "\n").encode() if data_idx else b""
    p = workdir / f"gzip_bomb{ext}.gz"
    synth.gzip_stream(p, unit, BOMB_BYTES // MB, head=head)
    # No tracemalloc here: under it the per-line loop over ~16M blank lines
    # (until the 100:1 ratio trips) takes long enough to matter; the zip
    # bomb and the long line carry the memory ceiling.
    out.append(Hostile("gzip_bomb", p, f"upload{ext}.gz", "too_large", "gz"))

    # zip
    member = f"genome{ext}"
    put("zip_traversal", synth.zip_bytes([("../importkit_escape" + ext, seed)]), "upload.zip",
        suffix=".zip", want="refuse", escape_names=("importkit_escape" + ext,))
    put("zip_absolute", synth.zip_bytes([("/tmp/importkit_abs_escape" + ext, seed)]), "upload.zip",
        suffix=".zip", want="refuse", escape_names=("importkit_abs_escape" + ext,))
    put("zip_symlink", synth.zip_bytes([(member, b"/etc/passwd")], symlinks=(member,)), "upload.zip",
        suffix=".zip", want="refuse")
    put("zip_empty", synth.zip_bytes([]), "upload.zip", suffix=".zip", want="refuse")
    put("zip_two_members", synth.zip_bytes([("a" + ext, seed), ("b" + ext, seed)]), "upload.zip",
        suffix=".zip", want="refuse")
    put("zip_nested", synth.zip_bytes([("inner.zip", synth.zip_bytes([(member, seed)]))]), "upload.zip",
        suffix=".zip", want="refuse")
    put("zip_encrypted", synth.zip_bytes([(member, seed)], encrypted=(member,)), "upload.zip",
        suffix=".zip", want="refuse")
    put("zip_nine_entries", synth.zip_bytes([(f"d{i}/" if i else member, b"" if i else seed)
                                            for i in range(9)]), "upload.zip", suffix=".zip",
        want="refuse")
    put("zip_count_lies", _decoy_eocd_zip(member, seed), "upload.zip", suffix=".zip", want="refuse")
    put("zip_decoy_eocd", _decoy_eocd_zip(member, seed, second=True), "upload.zip", suffix=".zip",
        want="refuse")
    whole = synth.zip_bytes([(member, seed)])
    put("zip_truncated", whole[: len(whole) // 2], "upload.zip", suffix=".zip", want="refuse")
    p = workdir / "zip_bomb.zip"
    synth.zip_stream_member(p, member, unit, BOMB_BYTES // MB, head=head)
    out.append(Hostile("zip_bomb", p, "upload.zip", "too_large", "zip", MEMORY_CEILING))
    return out


def csv_inputs(seed: bytes, workdir: Path, ext: str = ".csv") -> list[Hostile]:
    """N-P2/N-P3/N-T1/N-P1 inputs for a CSV importer: record and field
    caps, numbers float() would take, hostile names, encodings."""
    text = seed.decode("utf-8-sig")
    lines = text.replace("\r\n", "\n").split("\n")
    header, rows = lines[0], [ln for ln in lines[1:] if ln.strip()]
    first = rows[0] if rows else header
    cols = header.split(",")
    out: list[Hostile] = []

    def put(name, data, want, **kw):
        p = workdir / f"{name}{ext}"
        p.write_bytes(data)
        out.append(Hostile(name, p, f"upload{ext}", want, **kw))

    def with_rows(extra_rows):
        return ("\n".join([header] + rows + extra_rows) + "\n").encode()

    def field_row(i, value):
        f = first.split(",")
        f[i] = value
        return ",".join(f)

    text_col = next((i for i, c in enumerate(cols) if "name" in c.lower() or c.lower() in ("food", "meal")),
                    len(cols) - 1)
    num_col = next((i for i, c in enumerate(cols) if "cal" in c.lower() or "energy" in c.lower()), 1)

    # One 50 MB quoted field: a line cap doesn't see it if the reader joins
    # quoted newlines, and csv.field_size_limit must not be raised (N-P2).
    p = workdir / f"csv_quoted_field_bomb{ext}"
    with open(p, "wb") as f:
        f.write((header + "\n").encode())
        pre = first.split(",")[:text_col]
        f.write(((",".join(pre) + ",") if pre else "").encode() + b'"')
        chunk = (b"A" * 1023 + b"\n")
        for _ in range(LONG_LINE_BYTES // 1024):
            f.write(chunk)
        f.write(b'"\n')
    out.append(Hostile("csv_quoted_field_bomb", p, f"upload{ext}", "refuse", memory_ceiling=MEMORY_CEILING))
    # A 20 KB record made of quoted fields under 1 KB each, spanning lines.
    big = '"' + ("x" * 60 + "\n") * 12 + '"'
    put("csv_record_over_16kb", with_rows([",".join([big] * max(len(cols), 1) * 2)]), "tolerate")
    put("wide_csv", ("\n".join([header + "".join(f",extra{i}" for i in range(10000))] +
                               [r + "," * 10000 for r in rows[:3]]) + "\n").encode(), "refuse")
    put("field_over_1kb", with_rows([field_row(text_col, "B" * 2048)]), "tolerate")
    put("nan_inf_underscore", with_rows([field_row(num_col, v) for v in
                                         ("nan", "inf", "-inf", "1e308", "1_000", "0x1F", "\u0661\u0662")]),
        "tolerate")
    put("bidi_zero_width_name", with_rows([field_row(text_col, "Oat\u200bs \u202egnp.exe\u202c")]), "tolerate")
    put("markdown_image_name",
        with_rows([field_row(text_col, '"![x](https://example.invalid/p.png?d=1) [y](javascript:alert(1))"')]),
        "tolerate")
    put("utf16_bom", text.encode("utf-16"), "tolerate")
    put("utf16_no_bom", text.encode("utf-16-le"), "refuse")
    put("cp1252_unknown_header", ("\n".join([header + ",R\u00e9sum\u00e9"] + [r + ",caf\u00e9" for r in rows])
                                  + "\n").encode("cp1252"), "refuse")
    # 500,001 rows: the row cap (or the 32 MB raw cap) refuses it.
    p = workdir / f"too_many_rows{ext}"
    with open(p, "wb") as f:
        f.write((header + "\n").encode())
        row = (first + "\n").encode()
        block = row * 1000
        for _ in range(501):
            f.write(block)
    out.append(Hostile("too_many_rows", p, f"upload{ext}", "refuse"))
    return out


def _xlsx_parts(seed: bytes) -> dict:
    with zipfile.ZipFile(io.BytesIO(seed)) as z:
        return {n: z.read(n) for n in z.namelist()}


def xlsx_inputs(seed: bytes, workdir: Path, max_sheets: int = 8) -> list[Hostile]:
    """N-X2/N-X3 workbooks, each the seed with one part made hostile."""
    out: list[Hostile] = []
    base = _xlsx_parts(seed)
    sst = "xl/sharedStrings.xml"

    def put(name, parts, want, **kw):
        p = workdir / f"{name}.xlsx"
        p.write_bytes(synth.xlsx_from_parts(parts))
        out.append(Hostile(name, p, "upload.xlsx", want, **kw))

    def doctype(decl):
        body = base[sst].decode()
        head, _, rest = body.partition("\n")
        return f"{head}\n{decl}\n{rest}"

    xxe = dict(base)
    body = doctype('<!DOCTYPE sst [<!ENTITY xxe SYSTEM "file:///etc/passwd">]>')
    xxe[sst] = body.replace("<si><t", "<si><t>&xxe;</t></si><si><t", 1).encode()
    put("xlsx_xxe", xxe, "refuse")
    lol = dict(base)
    ents = '<!ENTITY a0 "lol">' + "".join(f'<!ENTITY a{i} "{("&a%d;" % (i - 1)) * 10}">' for i in range(1, 10))
    body = doctype(f"<!DOCTYPE sst [{ents}]>")
    lol[sst] = body.replace("<si><t", "<si><t>&a9;</t></si><si><t", 1).encode()
    put("xlsx_billion_laughs", lol, "refuse", memory_ceiling=MEMORY_CEILING)
    bomb = dict(base)
    filler = "<si><t>" + "Z" * 1000 + "</t></si>"
    body = base[sst].decode()
    bomb[sst] = body.replace("</sst>", filler * (24 * 1024) + "</sst>").encode()
    put("xlsx_shared_strings_bomb", bomb, "refuse", memory_ceiling=MEMORY_CEILING)
    vba = dict(base)
    vba["xl/vbaProject.bin"] = b"\xd0\xcf\x11\xe0 synthetic vba"
    n_sheets = sum(1 for k in base if k.startswith("xl/worksheets/sheet"))
    vba["[Content_Types].xml"] = synth.content_types(
        n_sheets, '<Default Extension="bin" ContentType="application/vnd.ms-office.vbaProject"/>',
        main="application/vnd.ms-excel.sheet.macroEnabled.main+xml").encode()
    put("xlsx_vba", vba, "refuse")
    ext_link = dict(base)
    ext_link["xl/externalLinks/externalLink1.xml"] = (
        b'<?xml version="1.0" encoding="UTF-8"?>\n<externalLink xmlns="http://schemas.openxmlformats.org/'
        b'spreadsheetml/2006/main"><externalBook r:id="rId1" xmlns:r="http://schemas.openxmlformats.org/'
        b'officeDocument/2006/relationships"/></externalLink>')
    ext_link["xl/externalLinks/_rels/externalLink1.xml.rels"] = (
        b'<?xml version="1.0" encoding="UTF-8"?>\n<Relationships xmlns="http://schemas.openxmlformats.org/'
        b'package/2006/relationships"><Relationship Id="rId1" Type="http://schemas.openxmlformats.org/'
        b'officeDocument/2006/relationships/externalLinkPath" Target="https://example.invalid/x.xlsx" '
        b'TargetMode="External"/></Relationships>')
    put("xlsx_external_link", ext_link, "refuse")
    nested = dict(base)
    nested["xl/embeddings/inner.zip"] = synth.zip_bytes([("inner.csv", b"a,b\n1,2\n")])
    put("xlsx_nested_archive", nested, "refuse")
    huge = dict(base)
    for k in [k for k in base if k.startswith("xl/worksheets/sheet")]:
        huge[k] = re.sub(rb'<dimension ref="[^"]*"/>', b'<dimension ref="A1:XFD1048576"/>', base[k])
    put("xlsx_huge_dimension", huge, "tolerate", memory_ceiling=MEMORY_CEILING)
    # A row-number gap: read-only openpyxl yields one blank row per missing
    # number, about a million here, after the seed's header (HUD-117).
    gap = dict(base)
    for k in [k for k in base if k.startswith("xl/worksheets/sheet")]:
        gap[k] = base[k].replace(b"</sheetData>", b'<row r="1048576"><c r="A1048576" t="inlineStr"><is><t>x'
                                 b'</t></is></c></row></sheetData>')
    put("xlsx_gap_row", gap, "refuse")
    # The seed's own sheets plus empty ones, one past the importer's cap
    # (N-X3 as amended by HUD-117).
    many = dict(base)
    sheets = sorted(k for k in base if k.startswith("xl/worksheets/sheet"))
    wb, rels = many["xl/workbook.xml"].decode(), many["xl/_rels/workbook.xml.rels"].decode()
    total = max_sheets + 1
    for i in range(len(sheets) + 1, total + 1):
        many[f"xl/worksheets/sheet{i}.xml"] = (
            b'<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n<worksheet xmlns="http://schemas.'
            b'openxmlformats.org/spreadsheetml/2006/main"><sheetData/></worksheet>')
        wb = wb.replace("</sheets>", f'<sheet name="Extra{i}" sheetId="{i}" r:id="rX{i}"/></sheets>')
        rels = rels.replace("</Relationships>", f'<Relationship Id="rX{i}" Type="http://schemas.openxmlformats'
                            f'.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet{i}.xml"/>'
                            "</Relationships>")
    many["xl/workbook.xml"], many["xl/_rels/workbook.xml.rels"] = wb.encode(), rels.encode()
    many["[Content_Types].xml"] = synth.content_types(total).encode()
    put("xlsx_too_many_sheets", many, "refuse")
    trunc = synth.xlsx_from_parts(base)
    p = workdir / "xlsx_truncated.xlsx"
    p.write_bytes(trunc[: len(trunc) // 2])
    out.append(Hostile("xlsx_truncated", p, "upload.xlsx", "refuse"))
    return out


def _decoy_eocd_zip(member: str, seed: bytes, n: int = 13, second: bool = False) -> bytes:
    """A zip of `n` members whose End-Of-Central-Directory record declares
    one entry. zipfile ignores the declared count and parses all `n`, so a
    counter that trusts the record is fooled. With `second`, the record's
    comment also holds another EOCD signature (a decoy record)."""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_STORED) as z:
        z.writestr(member, seed)
        for i in range(1, n):
            z.writestr(f"pad{i}.txt", b"x")
    data = buf.getvalue()
    eocd = data.rfind(b"PK\x05\x06")
    _sig, _d, _cd, _on, _tot, cd_size, cd_off, _clen = struct.unpack("<4sHHHHIIH", data[eocd:eocd + 22])
    comment = (b"decoy " + struct.pack("<4sHHHHIIH", b"PK\x05\x06", 0, 0, 1, 1, 0, 0, 0)) if second else b""
    rec = struct.pack("<4sHHHHIIH", b"PK\x05\x06", 0, 0, 1, 1, cd_size, cd_off, len(comment))
    return data[:eocd] + rec + comment


def escaped(h: Hostile, roots) -> list[str]:
    """Files a traversal member must not have produced."""
    found = []
    for name in h.escape_names:
        for root in roots:
            for cand in (Path(root) / name, Path("/tmp") / name):
                if cand.exists():
                    found.append(str(cand))
                    try:
                        os.unlink(cand)
                    except OSError:
                        pass
    return found
