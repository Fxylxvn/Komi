# Komi

Komi is a lightweight, offline manga conversion utility for Kobo e-readers. It
turns folders of JPEG and PNG scans into lossless, metadata-rich EPUB 3 Fixed
Layout books (`.kepub.epub`) or CBZ archives, without touching the originals.

> **Status: v0.0.1, an early prototype.** Only the conversion engine and a
> temporary command-line interface exist. There is no graphical interface yet,
> and the output has not been tested on a physical Kobo device.

## Features

- Single-volume and batch folder conversion with naturally sorted filenames and
  volume directories.
- Sequential volume numbering from a configurable starting number, including
  after an individual volume fails.
- Lossless JPEG and PNG storage, optional SHA-256 image verification, and
  before/after size reporting.
- EPUB 3 Fixed Layout output with one XHTML/SVG page per image, a cover
  declaration, reading-direction metadata, and EPUB 3 series metadata.
- CBZ output with predictable zero-padded image names.
- Pre-conversion collision checks, no-overwrite default, temporary-file
  publication, validation, and cleanup after errors or cancellation.
- Callback-based progress independent of the CLI, ready for later integration.
- English console messages throughout.

Not included in this milestone: GUI/pywebview, image processing, device
profiles, installers, executable packaging, or automatic updates.

## Requirements and formats

- Python **3.12 or newer** (developed and tested with Python 3.12.14).
- [Pillow](https://python-pillow.org/) for image inspection only.
- Windows 10 or Windows 11 is the primary target; the engine is
  platform-independent and also runs on macOS and Linux.

Input: `.jpg`, `.jpeg`, and `.png` files, with case-insensitive extensions.
Single-volume mode expects the images directly in the selected folder. Batch
mode expects one immediate subdirectory per volume. Nested image directories
are rejected rather than silently skipped.

Output: `.kepub.epub` (default) or `.cbz`. Images are never resized, rotated,
cropped, enhanced, or converted to another format.

## Windows installation

Install Python 3.12 or newer from [python.org](https://www.python.org/downloads/windows/)
and open PowerShell in the project directory:

```powershell
cd C:\Komi
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install --upgrade pip
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
```

If the `py` launcher is unavailable, use `python` in place of `py -3.12`.
The commands below call the virtual environment's Python directly, so
activation is not required.

For development and tests:

```powershell
.\.venv\Scripts\python.exe -m pip install -r requirements-dev.txt
.\.venv\Scripts\python.exe -m pytest
```

## Usage

Single volume:

```powershell
.\.venv\Scripts\python.exe .\main.py "D:\Manga\Berserk\Tom 01" `
  --series "Berserk" --author "Kentaro Miura" --output "D:\Komi\Output"
```

Batch with verification:

```powershell
.\.venv\Scripts\python.exe .\main.py "D:\Manga\Berserk" --batch `
  --series "Berserk" --author "Kentaro Miura" `
  --output "D:\Komi\Output" --verify
```

Batch to CBZ with custom title and starting number:

```powershell
.\.venv\Scripts\python.exe .\main.py "D:\Manga\Berserk" --batch `
  --series "Berserk" --author "Kentaro Miura" --format cbz `
  --start-volume 5 --title-template "{series} Vol. {volume:02}" `
  --output "D:\Komi\Output"
```

Defaults: language `pl`, starting volume `1`, title
`{series} - Tom {volume:02}`, direction `rtl`, format `kepub`.

`--batch` numbers the naturally sorted immediate subdirectories sequentially.
It does not parse volume numbers from folder names. A failed directory keeps
its planned number, so later outputs keep their original numbering.

`--direction rtl` or `--direction ltr` changes only the EPUB spine's
`page-progression-direction`. Page order always follows the sorted source
images.

Title templates accept only `{series}` and `{volume}`; numeric format
specifiers such as `{volume:02}`, `{volume:03}`, and `{volume:02d}` are
supported. Unknown fields, attribute access, conversions, nested fields, and
malformed templates are rejected.

`--language` takes a BCP 47 tag such as `pl`, `en`, `ja`, or `pt-BR`.
Titles, authors, and series names accept Unicode, including Polish and
Japanese text.

`--verify` hashes each source image and its archived copy with SHA-256 after
generation. It confirms byte-for-byte preservation but is optional and adds
reading time.

Existing outputs are skipped unless `--overwrite` is supplied. Skipped volumes
are reported separately and do not cause a non-zero exit code; failed volumes
do. `--overwrite` replaces an existing file only after the replacement has
been generated, structurally validated, and optionally verified.

Use `.\.venv\Scripts\python.exe .\main.py --help` for the complete option list.

## Lossless conversion

Pillow opens each source sequentially to read its dimensions, detected format,
and validate it. Komi does **not** use Pillow's `save()` during conversion.
Each original file is streamed directly into the output archive: JPEG and PNG
entries use `ZIP_STORED`, while XHTML, CSS, OPF, navigation, and container XML
use `ZIP_DEFLATED`. The first JPEG or PNG is the embedded cover and its single
image asset is reused by the first reading-sequence page; Komi does not create
a duplicate cover image or cover page.

For EPUB output, each page is a separate XHTML document with a viewport and
inline SVG matching the actual pixel dimensions. The SVG uses
`preserveAspectRatio="xMidYMid meet"` and a full-area, zero-margin page layout,
so portrait, landscape, and double-page scans stay complete. Inline SVG page
manifests declare `properties="svg"`. There is no JavaScript, external
resource, visible navigation, or artificial page padding.

Metadata includes a UUID identifier, generated title, author, language,
modification time, cover declaration, `rendition:layout` of `pre-paginated`,
`rendition:spread` of `none`, and EPUB 3 collection metadata:
`belongs-to-collection`, `collection-type` (`series`), and `group-position`
with the required refinements.

Generated filenames are made safe for Windows: invalid characters are
replaced, reserved device names are prefixed, trailing spaces and periods are
removed, and UTF-16 length is bounded. The embedded book title is left
unchanged. Generated files are written to a temporary file in the destination
directory and published only after validation succeeds.

## Kobo compatibility and limitations

Komi writes a standards-valid EPUB 3 Fixed Layout publication using the
image-only XHTML/SVG page structure described in the
[Kobo EPUB Guidelines](https://github.com/kobolabs/epub-spec), and names it
`.kepub.epub` as required for this milestone. The `kepub` name is a Kobo
sideloading convention, not a separate standard, and changing an extension
alone does not make an arbitrary EPUB well-formed or reader-compatible.

The same Kobo guidelines currently say that, for sideloaded **Fixed Layout**
titles, Kobo WebKit is selected with `.fxl.kepub.epub`; ordinary sideloaded
EPUBs use `.kepub.epub`. Komi v0.0.1 deliberately does not add that extra
suffix. This is an **unverified Kobo-specific behavior**. For a device test,
try the generated `.kepub.epub` first; to test the documented Fixed Layout
sideload path, make a copy named `*.fxl.kepub.epub` on the device. Do not
assume either path is guaranteed until tested on your model and firmware.

Native Kobo firmware may ignore some series metadata embedded for USB
sideloading. Title, author, and the declared cover are embedded as required,
but sideloaded cover thumbnails and collection behavior can vary by firmware.
Komi does not modify the Kobo database, install patches, or require custom
firmware. Kobo's guidelines also note that sideloaded KEPUB files disable
bookmarking and note-keeping, and that very large images may render slowly;
Komi does not resize images to Kobo's suggested pixel limit.

EPUBCheck is not a runtime dependency. During v0.0.1 development, the
200-page benchmark EPUB and a smaller EPUB sample with mixed PNG/JPEG, Unicode
metadata, and a landscape page passed **EPUBCheck 5.4.0 and the Kobo-cited
4.2.6 with 0 errors and 0 warnings**. That is formal package validation, not a
physical-device test. See the
[EPUBCheck project](https://github.com/w3c/epubcheck). The
[kepubify documentation](https://pgaskin.net/kepubify/docs/) and
[EPUB 3.3 specification](https://www.w3.org/TR/epub-33/) were also consulted
for background; no external converter code is used.

## Benchmark

Run the synthetic 200-page mixed-format benchmark in a fresh, ignored folder:

```powershell
.\.venv\Scripts\python.exe .\benchmarks\benchmark.py --workdir .\.benchmark
Get-Content .\.benchmark\results.json
```

The script generates the images locally, converts the same volume to KEPUB and
CBZ, verifies every archived image independently, and reports conversion and
verification times plus structural overhead. It uses only Pillow and the
Python standard library. The pages are synthetic, so times and sizes are not a
representation of real scans, specific hardware, or Kobo reading performance.

## Project layout

```text
main.py                 argparse CLI
core/scanner.py         volume discovery, natural sorting, image inspection
core/metadata.py        metadata, title templates, filename safety
core/kepub.py           EPUB 3 Fixed Layout builder and validator
core/cbz.py             CBZ builder and validator
core/archive.py         shared ZIP, SHA-256, temporary-file helpers
core/converter.py       conversion orchestration and reporting
core/errors.py          shared expected-error base
tests/                  pytest suite using locally generated synthetic images
benchmarks/benchmark.py reproducible synthetic benchmark
```

The future desktop interface can import `ConversionOptions`, `convert`, and
the result/progress dataclasses from `core.converter` directly. It does not
need to invoke the CLI or a subprocess.

## License

[MIT](LICENSE). Copyright (c) 2026 Komi contributors.
