#!/usr/bin/env python3
"""
maipdf_recover.py - Rebuild PDFs from MaiPDF-style HTML files.

These HTML files embed a base64 PDF (var pdfData = '...') whose final piece
(the PDF's cross-reference index) is withheld and fetched from maipdf.com at
view time. The page content is all embedded, so we drop the broken tail,
add a minimal trailer, and let qpdf rebuild the index.

Usage:
    python3 maipdf_recover.py file1.html file2.html ...
    python3 maipdf_recover.py /path/to/folder          # every .html inside
    python3 maipdf_recover.py *.html -o /path/to/output

Limitations: files whose PDF is encrypted (the key needs data MaiPDF keeps on
its server) cannot be recovered; the script reports these as [FAIL].

Requires: Python 3.6+ and qpdf (https://github.com/qpdf/qpdf/releases,
          or: apt install qpdf / brew install qpdf / choco install qpdf).
Optional: pdfinfo (poppler) for a page-count sanity check.
"""
import argparse
import base64
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

PDFDATA_RE = re.compile(r"""var\s+pdfData\s*=\s*(['"])([A-Za-z0-9+/=\s]*?)\1""")
FILENAME_RE = re.compile(r"""filenameofthisfile\s*=\s*(['"])(.*?)\1""")
XREF_MARKERS = (b"/Type /XRef", b"/Type/XRef")
OBJ_HDR_RE = re.compile(rb"(\d+)\s+(\d+)\s+obj\b")


def extract_pdf_bytes(html_text):
    m = PDFDATA_RE.search(html_text)
    if not m:
        raise ValueError("no 'var pdfData' block found (not a MaiPDF-style file?)")
    b64 = re.sub(r"\s+", "", m.group(2))
    b64 = b64[: len(b64) // 4 * 4]  # drop the partial final quantum
    data = base64.b64decode(b64)
    if not data.startswith(b"%PDF"):
        raise ValueError("embedded data does not start with %PDF")
    fn = FILENAME_RE.search(html_text)
    return data, (fn.group(2) if fn else None)


def build_patched_pdf(data):
    """Cut off the truncated index and append a minimal trailer.

    Handles both layouts MaiPDF files use:
      * PDF 1.5+ files that end in a cross-reference *stream* (trailer info is
        in that stream's dictionary), and
      * older files that end in a classic "xref" table (trailer is missing).
    Encrypted files (an /Encrypt dictionary, usually with an empty user
    password) are detected and the /Encrypt entry is restored.
    """
    cut = None
    xref_pos = max(data.rfind(mk) for mk in XREF_MARKERS)
    head = b""
    if xref_pos != -1:
        hdrs = list(OBJ_HDR_RE.finditer(data, max(0, xref_pos - 600), xref_pos))
        if hdrs:
            cut = hdrs[-1].start()
            head = data[cut: xref_pos + 600]
    if cut is None:
        # Classic xref table (or none): keep everything up to the last
        # complete object.
        end = data.rfind(b"endobj")
        if end == -1:
            raise ValueError("no PDF objects found in embedded data")
        cut = end + len(b"endobj")

    body = data[:cut]
    headers = list(OBJ_HDR_RE.finditer(body))
    if not headers:
        raise ValueError("no PDF objects found in embedded data")

    def find_obj(pattern):
        """Return 'N G R' for the last object whose dictionary matches."""
        rx = re.compile(pattern)
        for m in reversed(headers):
            window = body[m.end(): m.end() + 400]
            stop = window.find(b"endobj")
            if stop != -1:
                window = window[:stop]
            if rx.search(window):
                return b"%s %s R" % (m.group(1), m.group(2))
        return None

    def from_head(key):
        m = re.search(rb"/%s\s+(\d+)\s+(\d+)\s+R" % key, head)
        return b"%s %s R" % (m.group(1), m.group(2)) if m else None

    root = from_head(b"Root") or find_obj(rb"^\s*<<[^>]*?/Type\s*/Catalog")
    if not root:
        raise ValueError("could not locate the document catalog (/Root)")
    info = from_head(b"Info")
    encrypt = from_head(b"Encrypt") or find_obj(rb"/Filter\s*/Standard")
    idm = re.search(rb"/ID\s*\[.*?\]", head, re.S)

    size = max(int(m.group(1)) for m in headers) + 1
    trailer = b"<</Root " + root + b" /Size %d" % size
    if info:
        trailer += b" /Info " + info
    if encrypt:
        trailer += b" /Encrypt " + encrypt
    if idm:
        trailer += b" " + idm.group(0)
    trailer += b">>"
    return body + b"\ntrailer\n" + trailer + b"\n%%EOF\n"


def run_qpdf(src, dst):
    # exit code 3 = succeeded with warnings (expected here)
    r = subprocess.run(["qpdf", str(src), str(dst)], capture_output=True, text=True)
    if r.returncode not in (0, 3) or not dst.exists():
        err = r.stderr.strip()
        if "invalid password" in err:
            raise RuntimeError(
                "file is encrypted and its key depends on a trailer/ID that MaiPDF "
                "withholds, so it cannot be rebuilt offline. Ask the sender for the "
                "original PDF.")
        raise RuntimeError("qpdf failed:\n" + err)


def page_count(pdf):
    if not shutil.which("pdfinfo"):
        r = subprocess.run(["qpdf", "--show-npages", str(pdf)], capture_output=True, text=True)
        return r.stdout.strip() if r.returncode == 0 else "?"
    r = subprocess.run(["pdfinfo", str(pdf)], capture_output=True, text=True)
    m = re.search(r"Pages:\s+(\d+)", r.stdout)
    return m.group(1) if m else "?"


def process(html_path, outdir):
    text = html_path.read_text(encoding="latin-1")  # 1:1 byte mapping, safe for base64
    data, orig_name = extract_pdf_bytes(text)
    patched = build_patched_pdf(data)

    stem = Path(orig_name).stem if orig_name else html_path.stem
    stem = re.sub(r'[\\/:*?"<>|]', "_", stem)
    out = outdir / f"{stem}.pdf"
    n = 1
    while out.exists():
        out = outdir / f"{stem}_{n}.pdf"
        n += 1

    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td) / "patched.pdf"
        tmp.write_bytes(patched)
        run_qpdf(tmp, out)
    return out, page_count(out)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("inputs", nargs="+", help="HTML files and/or folders containing them")
    ap.add_argument("-o", "--outdir", default="recovered_pdfs", help="output folder (default: recovered_pdfs)")
    args = ap.parse_args()

    if not shutil.which("qpdf"):
        sys.exit("qpdf not found on PATH. Install it first (see the header of this script).")

    files = []
    for item in args.inputs:
        p = Path(item)
        if p.is_dir():
            files += sorted(list(p.glob("*.html")) + list(p.glob("*.htm")))
        elif p.exists():
            files.append(p)
        else:
            print(f"[skip] not found: {item}")

    outdir = Path(args.outdir)
    outdir.mkdir(parents=True, exist_ok=True)

    ok = fail = 0
    for f in files:
        try:
            out, pages = process(f, outdir)
            print(f"[ok]   {f.name} -> {out}  ({pages} pages)")
            ok += 1
        except Exception as e:
            print(f"[FAIL] {f.name}: {e}")
            fail += 1
    print(f"\nDone: {ok} recovered, {fail} failed. Output folder: {outdir.resolve()}")


if __name__ == "__main__":
    main()
