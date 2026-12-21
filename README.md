# Komi

Komi is a lightweight, offline desktop manga converter for Kobo e-readers. It
turns folders of JPEG and PNG scans into lossless, metadata-rich EPUB 3 Fixed
Layout books (`.kepub.epub`) or CBZ archives without touching the originals.

> **Status: v0.1.0.** The desktop application and the original command-line
> interface are functional. Output has been checked with EPUBCheck, but it has
> not been tested on a physical Kobo device.

## What is included

- A single-screen native desktop window powered by **pywebview 6.2.1+** and the
  installed **Microsoft Edge WebView2** runtime on Windows.
- A refined dark theme with light and system options, vanilla HTML/CSS/JS, and
  locally stored Lucide SVG icons. There are no remote fonts, CDNs, Node.js, or
  frontend framework dependencies.
- Folder import through native folder pickers or drag-and-drop of real folders.
  `Add folder` adds one or more individual volumes; `Import series` imports the
  naturally sorted immediate subfolders of a parent directory.
- Cover thumbnails from the first image, page counts, source sizes, live title
  previews, editable metadata, batch numbering, and per-volume status/errors.
- Queue reordering with drag handles (mouse) or `Alt+Up` / `Alt+Down` (keyboard),
  manual volume numbers, reset to automatic numbering, individual removal, and
  clearing the queue.
- KEPUB and CBZ conversion through the existing engine, callback progress,
  cooperative page-boundary cancellation, SHA-256 verification, and safe output
  replacement.
- An explicit conflict dialog for existing outputs: skip, replace, or cancel.
  Nothing is overwritten silently.
- Persistent JSON preferences, safe defaults after corrupt settings, local
  diagnostic logging, and window-close confirmation while work is running.

Not included in v0.1.0: image resizing/cropping/enhancement, device profiles,
executable packaging, installers, automatic updates, or a portable settings
export. The conversion engine remains independent of pywebview.

## Requirements and formats

- Python **3.12 or newer**.
- **Pillow** for image inspection and UI thumbnails only.
- **pywebview** with the system WebView2 runtime. WebView2 is included with
  Windows 11; Windows 10 may need the
  [Evergreen WebView2 Runtime](https://developer.microsoft.com/microsoft-edge/webview2/).
- Windows 10/11 is the primary target. The engine and UI are otherwise
  platform-independent.

Input is `.jpg`, `.jpeg`, and `.png`, with case-insensitive extensions. In a
volume folder, images must be directly inside that folder; nested image
folders are reported rather than silently skipped. A series import expects
one immediate subfolder per volume.

Output is `.kepub.epub` (default) or `.cbz`. Source images are never resized,
rotated, cropped, enhanced, or converted to another encoding.

## Windows installation

Open PowerShell in the repository root:

```powershell
cd C:\Komi
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install --upgrade pip
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
```

If `py` is unavailable, use `python` instead of `py -3.12`.

For development and tests:

```powershell
.\.venv\Scripts\python.exe -m pip install -r requirements-dev.txt
.\.venv\Scripts\python.exe -m pytest
```

## Launch the desktop app

```powershell
cd C:\Komi
.\.venv\Scripts\python.exe .\main.py
```

With no arguments, Komi opens its native window. With command-line arguments,
the same entry point runs the CLI instead.

A typical series conversion:

1. Select **Import series** and choose the parent folder containing the
   volume folders. Alternatively, drag folder(s) from Explorer onto the window.
   **Add folder** adds individual volume folders (multi-select is supported).
2. The series field is filled from the parent folder name only when it is empty.
   Enter or edit the author, series, language, and template as needed. Titles
   update live; invalid templates show an inline error and disable conversion.
3. Under **Output**, choose KEPUB or CBZ, then choose the output folder. The last
   valid output folder is remembered between launches.
4. Check the queue. Drag a handle to reorder, use `Alt+Up` / `Alt+Down` from a
   focused handle, edit a volume number, or remove entries. Reordering changes
   automatic numbers and titles; a manually edited number stays with its volume.
   **Use automatic numbering** clears all manual numbers.
5. Select **Convert all**. If output files already exist, choose **Skip existing
   files**, **Replace existing files**, or **Cancel**.

During conversion the bottom area shows overall progress, the current book,
volume index, page count, operation, percentage, and **Cancel**. Cancellation
is cooperative: it takes effect at the next safe page boundary, keeps finished
books, and removes incomplete temporary archives. Closing the native window
during work asks for confirmation and waits for safe cancellation and cleanup.

After completion the queue stays visible with individual statuses. A failed
volume shows its message inline; select the message to show the full error.
The summary shows converted, failed, skipped and cancelled counts, elapsed time,
and output size, with **Open folder** and a persistent **Convert all** action.

### Settings and preferences

The gear opens a small settings dialog with Dark / Light / System theme (Dark
by default), **Verify image integrity** (off by default), and **Open the output
folder when finished** (off by default).

Preferences persist in `%LOCALAPPDATA%\Komi\settings.json`. Stored fields are
theme, output format, reading direction, language, title template, last valid
output directory, verification preference, and automatic-open preference.
Series and author names, starting volume, imported queue, thumbnails, image
data, and conversion history are session-only. Missing or invalid settings
fall back to safe defaults; invalid individual values are reset without
discarding the valid ones. Writes use a temporary file and atomic replace.
Diagnostics go to `%LOCALAPPDATA%\Komi\komi.log`.

### Reading and metadata

`--direction rtl` / `ltr` (or the Reading control) changes only EPUB page
progression; page order always follows the sorted source images. KEPUB embeds
title, author, language, series position, UUID, modification timestamp, cover
declaration, fixed-layout declarations, and reading direction. CBZ stores images
only: the generated title affects the filename, while author, language, series,
and direction are not embedded. The UI states this when CBZ is selected.

## Command-line interface

The v0.0.1 CLI remains available whenever arguments are supplied. Defaults are
language `pl`, starting volume `1`, title `{series} - Tom {volume:02}`,
direction `rtl`, format `kepub`.

```powershell
# Single volume
.\.venv\Scripts\python.exe .\main.py "D:\Manga\Berserk\Tom 01" `
  --series "Berserk" --author "Kentaro Miura" --output "D:\Komi\Output"

# All immediate subdirectories, in natural order, with SHA-256 verification
.\.venv\Scripts\python.exe .\main.py "D:\Manga\Berserk" --batch `
  --series "Berserk" --author "Kentaro Miura" `
  --output "D:\Komi\Output" --verify

# CBZ with a custom template and starting number
.\.venv\Scripts\python.exe .\main.py "D:\Manga\Berserk" --batch `
  --series "Berserk" --author "Kentaro Miura" --format cbz `
  --start-volume 5 --title-template "{series} Vol. {volume:02}" `
  --output "D:\Komi\Output"
```

Use `.\.venv\Scripts\python.exe .\main.py --help` for all flags. Title templates
accept only `{series}` and `{volume}` with optional numeric format specifiers.
`--overwrite` replaces only after generation, validation, and optional
verification succeed. Without it, existing files are skipped; skipped volumes
do not set a non-zero exit code, while failed volumes do.

## Lossless conversion

Pillow opens each original sequentially to inspect and validate it. The
conversion engine never calls Pillow `save()` and never writes to a source file.
Original bytes are streamed directly into the archive: JPEG/PNG entries use
`ZIP_STORED`, and EPUB textual resources use `ZIP_DEFLATED`. Thumbnails are
small separately encoded previews used only in the UI; they are never written
into a book.

EPUB output uses one XHTML/SVG document per page, actual pixel dimensions for
the viewport, `preserveAspectRatio="xMidYMid meet"`, zero page margins, and no
JavaScript or external resources. The first image is the single cover asset and
the first reading-sequence page; no duplicate cover is generated. EPUB 3
collection metadata uses `belongs-to-collection`, `collection-type`, and
`group-position` with refinements. `--verify` or the integrity setting compares
every source image with its archived copy using SHA-256.

Generated filenames are Windows-safe, including invalid characters, reserved
device names, trailing spaces/periods, and UTF-16 length bounds. The embedded
title is not changed to fit a filename.

## Kobo compatibility and limitations

Komi writes standards-valid EPUB 3 Fixed Layout publications using the
image-only XHTML/SVG structure described in the
[Kobo EPUB Guidelines](https://github.com/kobolabs/epub-spec), named
`.kepub.epub` as required for this milestone. A KEPUB name is a sideloading
convention, not a separate standard, and an extension alone does not make an
arbitrary EPUB compatible.

Kobo's current guidelines say sideloaded **Fixed Layout** titles select Kobo
WebKit with `.fxl.kepub.epub`. Komi v0.1.0 still writes `.kepub.epub`. This is an
**unverified Kobo-specific behavior**: for a device test, try the generated
file first, then test a copy named `*.fxl.kepub.epub` on the device if needed.
Do not assume either path is guaranteed until tested on your model and firmware.

Native Kobo firmware may ignore some series metadata on USB sideloads; title,
author, and cover are embedded but sideloaded cover thumbnails and collections
vary by firmware. Komi never modifies the Kobo database or requires patches or
custom firmware. Kobo notes that sideloaded KEPUB files may disable bookmarking
and note-keeping and that very large images can render slowly; Komi does not
resize images to Kobo's suggested pixel limits.

The GUI's drag-and-drop uses pywebview's supported DOM drop event
(`DOMEventHandler` on `document.drop`). On WebView2, pywebview enriches the
event with genuine `pywebviewFullPath` filesystem paths; the frontend never
relies on browser `File.path`. The JS drop visuals are only feedback, and the
native folder pickers remain the fallback. External Explorer drag-and-drop was
not exercised by the automated suite in this environment; native picker flows
and the drop handler were tested.

EPUBCheck is not a runtime dependency. GUI-produced sample EPUBs and the
synthetic benchmark EPUB passed **EPUBCheck 5.4.0 and 4.2.6 with 0 fatals,
0 errors, and 0 warnings**. This is package validation, not a physical-device
test.

Other limitations: no GUI localization (English only); no nested-folder
recursion; CBZ has no `ComicInfo.xml`; pending queues are not restored after
restart; very large images may be slow; and native Explorer drag-and-drop
behavior depends on WebView2/pywebview.

## Tests and benchmark

```powershell
.\.venv\Scripts\python.exe -m pytest
.\.venv\Scripts\python.exe .\benchmarks\benchmark.py --workdir .\.benchmark
Get-Content .\.benchmark\results.json
```

The automated suite uses locally generated synthetic PNG/JPEG images and covers
the existing engine, CLI compatibility, settings recovery, GUI-facing
validation, queue numbering/reordering, import deduplication, conflict handling,
cancellation, cleanup, worker shutdown, and a complete multi-volume conversion.
The benchmark generates 200 synthetic pages and reports sizes, conversion time,
verification time, and EPUB structural overhead. It is not a measurement of real
manga scans or Kobo reading performance. Generated benchmark books stay outside
version control.

## Project layout

```text
main.py                    GUI with no arguments; CLI with arguments
gui.py                     pywebview window, controller, API, worker threads
core/converter.py          conversion engine, progress, cooperative cancellation
core/scanner.py            volume discovery, natural sorting, image inspection
core/metadata.py           metadata, title templates, filename safety
core/kepub.py              EPUB 3 Fixed Layout builder and validator
core/cbz.py                CBZ builder and validator
core/archive.py            shared ZIP, SHA-256, and temporary-file helpers
core/settings.py           small JSON preferences store
ui/index.html              semantic single-screen interface
ui/styles.css              dark, light, and system themes; responsive layout
ui/app.js                  vanilla JavaScript bridge client and DOM logic
ui/assets/icons/           local Lucide SVGs and their license notices
benchmarks/benchmark.py    reproducible synthetic benchmark
tests/                     pytest suite
```

The desktop layer imports `ConversionOptions`, `convert`, and engine result
types directly. It never invokes the CLI as a subprocess, and no HTTP server is
used: the window loads the local `ui/index.html` via a `file://` URI and talks to
Python through the pywebview JavaScript bridge.

## License

[MIT](LICENSE). Copyright (c) 2026 Komi contributors. Lucide icons are ISC
licensed with Feather-derived MIT portions; see
[`ui/assets/icons/LUCIDE_LICENSE.txt`](ui/assets/icons/LUCIDE_LICENSE.txt).
