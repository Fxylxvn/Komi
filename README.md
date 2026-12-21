# Komi

Komi is a lightweight, offline desktop manga converter for Kobo e-readers. It
turns folders of JPEG and PNG scans into metadata-rich EPUB 3 Fixed Layout books
(`.kepub.epub`) or CBZ archives without modifying the originals.

> **Status: v0.2.0.** Physical Kobo testing of the v0.1 pathway confirmed that
> image quality, reading experience, output size, numbering and author metadata
> work correctly. v0.2 adds an in-memory volume editor, whole-volume image
> processing, settings copying and English/Polish interface localization. Its
> exports are package-validated; the new processing and editing paths have not
> yet been tested on a physical Kobo.

## What is included

- A single-window desktop interface on **pywebview 6.2.1+** and the installed
  **Microsoft Edge WebView2** runtime. Vanilla HTML/CSS/JS, local Lucide SVG
  icons, no remote assets, no HTTP server, no Node.js or frontend framework at
  runtime.
- Native folder pickers and real-folder drag-and-drop. `Add folder` adds
  individual volumes; `Import series` adds the naturally sorted immediate
  subfolders of a parent directory.
- A queue with cover previews, page counts, source sizes, live title previews,
  editable metadata, batch numbering, per-volume status/errors, mouse and
  keyboard reordering, manual volume numbers, and individual removal.
- A **full-workspace volume editor**: lazy page thumbnails, a large preview,
  zoom and pan, page reordering and exclusion, KEPUB cover choice, and
  whole-volume image processing with live previews.
- **Lossless processing**: optional automatic margin cropping, manual
  percentage crops, brightness, contrast, gamma, sharpness, grayscale and a
  uniform output margin. Processing is off by default.
- **Copy processing settings** to checked volumes or to all other volumes,
  without copying pages, cover, numbering or metadata.
- Complete **English and Polish** interface localization, stored independently
  from the language embedded in books.
- KEPUB and CBZ conversion through the engine, callback progress, cooperative
  cancellation, optional SHA-256 verification, and explicit skip/replace
  conflict handling.
- Persistent JSON preferences, recovery from corrupt settings, local diagnostic
  logging, and window-close confirmation while work is running.

Not included in v0.2: OCR, deskew, denoising, unlimited-history undo, a CLI
editor/processing interface, mounting devices, executable packaging or
installers. The conversion engine remains independent of pywebview.

## Requirements and formats

- Python **3.12 or newer**.
- **Pillow** for image inspection, thumbnails, previews and optional processing.
- **pywebview** with the system WebView2 runtime. WebView2 is included with
  Windows 11; Windows 10 may need the
  [Evergreen WebView2 Runtime](https://developer.microsoft.com/microsoft-edge/webview2/).
- Windows 10/11 is the primary target. No new third-party dependency was added
  for v0.2; the engine and UI remain otherwise platform-independent.

Input is `.jpg`, `.jpeg`, and `.png`, with case-insensitive extensions. Images
must be directly inside a volume folder; nested image folders are reported, not
silently skipped. A series import expects one immediate subfolder per volume.

Output is `.kepub.epub` (default) or `.cbz`. Source files are never modified,
resized, rotated, moved or overwritten. Image processing is non-destructive.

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
the same entry point runs the CLI.

### Main-screen workflow

1. Select **Import series** and choose the parent folder containing the volume
   folders, or drag folders from Explorer onto the window. **Add folder** adds
   individual volume folders (multi-select is supported).
2. The series field is filled from the parent folder name only when it is empty.
   Edit series, author, book language and title template as needed. Titles
   update live; invalid templates show an inline error and disable conversion.
3. Under **Output**, choose KEPUB or CBZ and an output folder. The last valid
   folder is remembered. The quality notice explains whether originals are
   passed through byte-for-byte or any volumes have active processing.
4. Check the queue. Drag the grip to reorder volumes, use `Alt+Up` / `Alt+Down`
   from a focused grip, edit a volume number, remove entries, or click a volume
   (or its sliders button) to open the **volume editor**. Reordering changes
   automatic numbers/titles; a manually edited number stays with its volume.
   **Use automatic numbering** clears all manual numbers.
5. Each row shows compact **Pages edited** and **Custom processing** badges when
   applicable. The copy icon opens **Copy processing settings**; the sliders
   button opens the editor; the × removes the volume.
6. Select **Convert all**. If output files already exist, choose **Skip existing
   files**, **Replace existing files**, or **Cancel**.

During conversion the bottom area shows overall progress, the current book,
volume index, page count, operation, percentage, and **Cancel**. Cancellation is
cooperative: it takes effect at the next safe page boundary, keeps finished
books, and removes incomplete temporary files. Closing the native window during
work asks for confirmation and waits for safe cancellation/cleanup.

After completion the queue retains individual statuses. A failed volume shows
its message inline; select the message for the full error. The summary shows
converted, failed, skipped and cancelled counts, elapsed time and output size,
with **Open folder** and a persistent **Convert all** action.

## Volume editor

Click a volume row or its sliders button to open the dedicated full-workspace
editor. The main queue, metadata and output settings stay in memory underneath;
the editor uses the full area below the top bar.

- **Left — Pages:** a scrollable list in reading order. Thumbnails are requested
  lazily for visible rows, with at most three requests in flight. A thumbnail
  cache lives only while that editor session is open.
- **Center — Preview:** a fit-to-screen preview of the selected page, page
  navigation, Fit / 100% / zoom buttons, pan, and a **Hold to view original**
  button.
- **Right — Image processing:** whole-volume controls with individual reset
  buttons and a state card that says either **Original-quality passthrough** or
  **Processed export · lossless PNG**.
- **Bottom — Reset, Cancel, Apply.** **Apply** validates and saves the draft to
  the in-memory queue, then returns to the main screen. **Cancel** discards the
  unsaved draft. **Reset** resets the whole draft (pages, exclusions, cover and
  processing) to the original defaults; nothing is saved until Apply. Changes
  survive switching the interface language while the editor is open.

### Pages, navigation, zoom and cover

- Click a page in the list, use the previous/next buttons, or use `Left` /
  `Right`, `PageUp` / `PageDown`, `Home` / `End` from the preview or page list.
  Up/Down moves through the list and Enter/Space selects a focused page. Focus
  stays visible and selected pages are outlined.
- Drag a page row to reorder it (a line marks the drop position), or focus it
  and press `Alt+Up` / `Alt+Down`.
- **Exclude page** marks a page as **Excluded** without deleting it. Excluded
  pages remain visible in the list, can be reselected, previewed and restored.
  At least one included page must remain. Excluded pages are omitted by both
  exporters.
- The default cover is the **first included page** in reading order. Select any
  other included page and choose **Set as cover**. The star flag follows the
  selected page. Cover choice never changes reading order and never duplicates
  an image: the cover is only a metadata declaration on an existing page.
- Excluding an explicitly chosen cover clears that choice; the resulting default
  is the first remaining included page. Restoring the page does not restore the
  old explicit cover. The cover is used by KEPUB only; CBZ has no cover
  declaration and its hint says so.
- **Fit** shows the whole page; **100%** maps one preview pixel to one CSS pixel;
  +/− and `+`/`-` zoom around the viewport centre, `Ctrl`+wheel zooms around
  the pointer, plain wheel/trackpad scrolling pans, dragging pans, double-click
  toggles Fit/100%, and `0`/`1` select Fit/100%. Pan is clamped so the page
  cannot be lost off-screen. Zoom/pan apply to whichever image is displayed.
- **Hold to view original** shows the unprocessed full original of the current
  page while pressed (mouse/touch hold or Space with preview focus); releasing
  returns to the processed preview. It never changes settings or exports.
- **Escape** closes the editor when focus is not in a text/number field; in a
  field it only leaves the field. The Cancel button always works. There is no
  requirement to use Escape.

Page order, exclusions and cover selection are saved per volume in memory.
They are not persisted after closing Komi.

### Image processing controls

All controls apply to the **entire volume**. Only the currently selected page is
processed by the live preview. Applying saves parameters; it does not process
any other page or write any export. The complete volume is processed only
during conversion.

| Control | Default | Range / meaning |
| --- | --- | --- |
| Automatic cropping | off | Detect and trim page margins independently on every included page using the same volume settings. |
| Auto-crop tolerance | 12 | 0–100 colour-difference threshold from the sampled page-background colour. |
| Auto-crop safety margin | 4 px | 0–100 px kept outside the detected content box so it is not clipped too tightly. |
| Manual crop: Top, Bottom, Left, Right | 0% each | Independent 0–95% per edge. Left + Right and Top + Bottom must each total less than 100%. |
| Brightness | 100% | 50–150% factor. |
| Contrast | 100% | 50–150% factor. |
| Gamma | 1.00 | 0.20–3.00; values above 1 brighten midtones, below 1 darken them. |
| Sharpness | 100% | 0–200% factor; 1.0 is neutral, below softens, above sharpens. |
| Grayscale | off | Convert included pages to luminance (`L`/`LA`). |
| Output margin | 0% | Optional uniform white border, 0–20% of the processed page's longest side. |

The deterministic order is: manual crop → automatic crop (when enabled) →
brightness → contrast → gamma → grayscale → sharpness → output margin. Automatic
cropping samples the median border colour, detects pixels beyond tolerance
individually per page, and expands the detected bounds by the safety margin.
The pipeline preserves alpha and uses RGB, RGBA, L or LA as appropriate. A
preview at most 1600 px on its longest side is returned for display with its full
processed dimensions; the export always uses the full processed resolution.

Every numeric parameter has its own reset button; the two switches also have
reset buttons. Controls are debounced by about 180 ms. A sequence token discards
older in-flight preview results after newer edits, a page change or closing the
editor. Preview errors are shown inline/toasted. Invalid crops disable Apply.

### Copying processing settings

The copy icon on every volume row opens **Copy processing settings**. Check one
or more target volumes and choose **Copy to selected (N)**, or use **Select all
others** and/or **All other volumes**. A notice reports how many volumes were
updated.

Only the image-processing parameter set is copied. Page order, page exclusions,
cover choice, volume numbers, titles, series/author/book-language settings,
reading direction and output preferences are never copied. Targets keep their
own page edits and metadata.

### Interface language

The gear opens **Settings**, with Dark/Light/System theme, **Interface language**
(`English` / `Polski`), SHA-256 verification and open-output-folder options.
Switching interface language updates the main screen, dialogs, tooltips,
validation messages, notices and an open editor immediately. The book metadata
language is a separate control in the main **Metadata** section and remains
independent. The interface language is persisted; the default is English.

Strings live in two simple UTF-8 JSON catalogs:
[`ui/locales/en.json`](ui/locales/en.json) and
[`ui/locales/pl.json`](ui/locales/pl.json). They are loaded locally; technical
details from third-party exceptions (for example a Pillow decoding error or OS
message) are shown verbatim inside a localized wrapper.

### Settings and preferences

Preferences persist in `%LOCALAPPDATA%\Komi\settings.json`: theme, interface
language, output format, reading direction, book metadata language, title
template, last valid output directory, verification, and automatic-open.
Series and author names, starting volume, queue, page edits, processing
settings, thumbnails, image data and conversion history are session-only.
Missing or invalid settings fall back safely; invalid individual fields are
reset without discarding valid ones. Writes use a temporary file and atomic
replace. Diagnostics go to `%LOCALAPPDATA%\Komi\komi.log`.

### Reading and metadata

`--direction rtl` / `ltr` (or **Reading**) changes only EPUB page progression.
KEPUB embeds title, author, book language, series position, UUID, modification
timestamp, cover declaration, fixed-layout declarations and reading direction.
CBZ stores images only: the generated title affects the filename; author,
language, series and direction are not embedded. The UI states this when CBZ is
selected. Page order always follows the chosen reading order; direction never
reverses it.

## Command-line interface

The original CLI remains available whenever arguments are supplied. It retains
its v0.1 behavior: all pages in natural source order, no processing, `.kepub.epub`
by default. Defaults are language `pl`, starting volume `1`, title
`{series} - Tom {volume:02}`, direction `rtl`, format `kepub`.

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
do not set a non-zero exit code, failed volumes do. The v0.2 editor, processing
parameters and copy-settings action are GUI features; the CLI has no equivalent
flags.

## Lossless export and processed PNG

With **no active processing** for a volume, included pages take a true
byte-for-byte passthrough path: their original JPEG/PNG files are streamed
unchanged into the archive with `ZIP_STORED`. Reordering pages, excluding pages
and/or choosing a non-default cover do not call Pillow `save()`, do not recompress
image bytes and never touch source files. EPUB textual resources use
`ZIP_DEFLATED`; images stay stored.

With **active processing**, only the included pages are decoded in full, passed
through the same `core.processing.apply_processing` function used for previews,
and saved as lossless PNG into a private temporary staging directory. The
existing KEPUB/CBZ builders then store those PNGs without further compression,
and the staging directory is removed after success, failure or cancellation.
Original files are never overwritten and never re-encoded in place. CBZ entries
in this mode use `.png` names too. There is no lossy processed-output option in
v0.2.

EPUB output uses one XHTML/SVG document per page, actual pixel dimensions for
the viewport, `preserveAspectRatio="xMidYMid meet"`, zero page margins, and no
JavaScript or external resources. The selected cover image is declared once via
the EPUB 3 `cover-image` manifest property and the legacy `cover` meta, on the
existing image at its normal position in the spine. It is not copied or moved;
the default is the first included page. EPUB collection metadata uses
`belongs-to-collection`, `collection-type`, and `group-position` refinements.

`--verify` or **Verify image integrity** compares each archived image with what
was intended to be written using SHA-256: the original source bytes for a
passthrough page, or the staged processed PNG for a processed page. Thumbnails
are separately encoded previews used only in the UI and are never written into
a book.

Generated filenames are Windows-safe, including invalid characters, reserved
device names, trailing spaces/periods, and UTF-16 length bounds. The embedded
title is not changed to fit a filename.

## Kobo compatibility and limitations

Physical Kobo testing of the v0.1 format confirmed image quality, reading
experience, output size, numbering and author metadata. Komi writes
standards-valid EPUB 3 Fixed Layout publications following the image-only
XHTML/SVG structure described in the
[Kobo EPUB Guidelines](https://github.com/kobolabs/epub-spec), named
`.kepub.epub`. A KEPUB name is a sideloading convention, not a separate standard.
Kobo's guides mention `.fxl.kepub.epub` for sideloaded Fixed Layout titles; this
edge was not part of the confirmed device test. Try the generated file first on
your own model/firmware.

Komi never modifies the Kobo database and requires no patches or custom
firmware. Sideloaded cover thumbnails, collections and some metadata can vary by
firmware. Kobo notes that sideloaded KEPUB files may disable bookmarking and
note-keeping and that very large images can render slowly. Komi does not
automatically resize to Kobo's suggested pixel limits; with processing active,
the output margin and grayscale options can increase or decrease file size and
should be checked on the device.

The GUI folder drop uses pywebview's supported DOM drop event
(`DOMEventHandler` on `document.drop`). On WebView2, pywebview enriches that
event with genuine `pywebviewFullPath` filesystem paths; the frontend never
relies on browser `File.path`. Folder pickers remain the fallback. External
Explorer drag-and-drop was not exercised by the automated suite in this
environment; page drag-and-drop inside the editor was exercised with WebView2
pointer input.

EPUBCheck is not a runtime dependency. Synthetic processed outputs produced
through the GUI were checked with **EPUBCheck 5.4.0 and 4.2.6: 0 fatals,
0 errors, 0 warnings, 0 infos**. This is package validation, not a physical
device test of the new editor/processing features.

Other limitations: no GUI installer or executable packaging; no CLI editing or
processing flags; no OCR/deskew/denoising; no undo history beyond Reset/Cancel;
queue edits, exclusions, covers and processing settings reset when Komi exits;
no nested folder recursion; CBZ has no `ComicInfo.xml`; very large images can be
slow, especially with auto-crop, sharpness and grayscale; technical details
inside third-party errors may remain in English while the surrounding UI is
localized; native Explorer folder drag-and-drop depends on WebView2/pywebview.

## Tests and benchmark

```powershell
.\.venv\Scripts\python.exe -m pytest
.\.venv\Scripts\python.exe .\benchmarks\benchmark.py --workdir .\.benchmark
Get-Content .\.benchmark\results.json
```

The suite uses local synthetic images and covers the existing engine and CLI,
settings recovery, GUI validation, import/numbering/reordering, conflict
handling, cancellation, worker shutdown, multi-volume conversion, every image
processing control, real per-page auto-crop behavior, preview/export parity,
page editing/cover selection for both exporters, passthrough byte identity,
processed PNG output, staging cleanup on success/failure/cancellation, lazy
editor thumbnails, saving/discarding editor drafts, copy-settings boundaries,
and English/Polish catalogs/placeholders/plural rules. The benchmark generates
200 synthetic pages and reports sizes and timing; it is not a measurement of
real manga scans or device reading performance.

## Project layout

```text
main.py                    GUI with no arguments; CLI with arguments
gui.py                     pywebview window, controller, editor API, workers
core/converter.py          conversion engine, PageSelection, cancellation
core/processing.py         validated processing settings and shared pixel pipeline
core/i18n.py               local catalog loader, placeholders, plural rules
core/scanner.py            volume discovery, natural sorting, image inspection
core/metadata.py           metadata, title templates, filename safety
core/kepub.py              EPUB 3 Fixed Layout builder and validator
core/cbz.py                CBZ builder and validator
core/archive.py            shared ZIP, SHA-256, and temporary-file helpers
core/settings.py           small JSON preferences store
ui/index.html              main screen, volume editor, dialogs
ui/styles.css              dark/light/system themes; responsive layout
ui/app.js                  vanilla JS bridge, lazy previews, debounce, editor UI
ui/locales/en.json         English interface catalog
ui/locales/pl.json         Polish interface catalog
ui/assets/icons/           local Lucide SVGs and their license notices
benchmarks/benchmark.py    reproducible synthetic benchmark
tests/                     pytest suite
```

The desktop layer imports `ConversionOptions`, `PageSelection`, `convert` and
engine result types directly. It never invokes the CLI as a subprocess and no
HTTP server is used: the window loads the local `ui/index.html` via a `file://`
URI and talks to Python through the pywebview JavaScript bridge. Interface
catalogs are plain local JSON files; no translation service or network request
is involved.

## License

[MIT](LICENSE). Copyright (c) 2026 Komi contributors. Lucide icons are ISC
licensed with Feather-derived MIT portions; see
[`ui/assets/icons/LUCIDE_LICENSE.txt`](ui/assets/icons/LUCIDE_LICENSE.txt).
