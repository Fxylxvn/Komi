"""EPUB 3 Fixed Layout generation for Kobo-style ``.kepub.epub`` files."""

from __future__ import annotations

import re
import zipfile
from collections.abc import Callable
from pathlib import Path
from xml.etree import ElementTree
from xml.sax.saxutils import escape as _xml_escape

from .archive import ArchiveValidationError, add_bytes, add_file
from .metadata import BookMetadata
from .scanner import ImageInfo, Volume

MIMETYPE = "application/epub+zip"
MIMETYPE_BYTES = MIMETYPE.encode("ascii")
CONTAINER_PATH = "META-INF/container.xml"
PACKAGE_PATH = "OEBPS/content.opf"
NAVIGATION_PATH = "OEBPS/nav.xhtml"
STYLESHEET_PATH = "OEBPS/styles/book.css"

_CONTAINER_NS = "urn:oasis:names:tc:opendocument:xmlns:container"
_OPF_NS = "http://www.idpf.org/2007/opf"
_DC_NS = "http://purl.org/dc/elements/1.1/"
_XHTML_NS = "http://www.w3.org/1999/xhtml"
_SVG_NS = "http://www.w3.org/2000/svg"
_XLINK_NS = "http://www.w3.org/1999/xlink"
_EPUB_NS = "http://www.idpf.org/2007/ops"
_XML_LANG = "{http://www.w3.org/XML/1998/namespace}lang"

_MODIFIED_PATTERN = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$")

_CHAPTER_WORDS = {
    "en": "Chapter",
    "pl": "Rozdział",
    "de": "Kapitel",
    "fr": "Chapitre",
    "es": "Capítulo",
    "it": "Capitolo",
}
_PAGE_WORDS = {
    "en": "Page",
    "pl": "Strona",
    "de": "Seite",
    "fr": "Page",
    "es": "Página",
    "it": "Pagina",
    "ja": "ページ",
}
_CONTENTS_WORDS = {
    "en": "Contents",
    "pl": "Spis treści",
    "de": "Inhalt",
    "fr": "Table des matières",
    "es": "Índice",
    "it": "Indice",
    "ja": "目次",
}

_BOOK_CSS = """@charset "UTF-8";

html,
body {
  width: 100%;
  height: 100%;
  margin: 0;
  padding: 0;
  overflow: hidden;
}

div.page {
  width: 100%;
  height: 100%;
  margin: 0;
  padding: 0;
}

.page .page-image {
  display: block;
  width: 100%;
  height: 100%;
  margin: 0;
  padding: 0;
}
"""

_CONTAINER_XML = f"""<?xml version="1.0" encoding="utf-8"?>
<container version="1.0" xmlns="{_CONTAINER_NS}">
  <rootfiles>
    <rootfile full-path="{PACKAGE_PATH}" media-type="application/oebps-package+xml"/>
  </rootfiles>
</container>
"""


def image_entry_paths(volume: Volume) -> tuple[str, ...]:
    """Return archive paths for the losslessly stored page images."""
    total = len(volume.images)
    width = max(4, len(str(total)))
    return tuple(
        f"OEBPS/images/image_{index:0{width}d}.{image.extension}"
        for index, image in enumerate(volume.images, start=1)
    )


def build_kepub(
    destination: Path,
    volume: Volume,
    metadata: BookMetadata,
    direction: str,
    progress: Callable[[int, int], None] | None = None,
    *,
    cover_index: int = 0,
) -> None:
    """Write an image-only EPUB 3 Fixed Layout publication."""
    if not volume.images:
        raise ValueError("Cannot build an EPUB from a volume with no images.")
    _check_direction(direction)
    _check_cover_index(cover_index, len(volume.images), ValueError)

    total = len(volume.images)
    width = max(4, len(str(total)))
    with zipfile.ZipFile(destination, "w", allowZip64=True) as archive:
        # OCF requires this exact entry first, stored, without extra fields.
        add_bytes(archive, "mimetype", MIMETYPE_BYTES, zipfile.ZIP_STORED)
        add_bytes(
            archive,
            CONTAINER_PATH,
            _CONTAINER_XML.encode("utf-8"),
            zipfile.ZIP_DEFLATED,
        )
        add_bytes(
            archive,
            PACKAGE_PATH,
            _package_document(metadata, direction, volume, cover_index).encode("utf-8"),
            zipfile.ZIP_DEFLATED,
        )
        add_bytes(
            archive,
            NAVIGATION_PATH,
            _navigation_document(metadata, volume).encode("utf-8"),
            zipfile.ZIP_DEFLATED,
        )
        add_bytes(
            archive,
            STYLESHEET_PATH,
            _BOOK_CSS.encode("utf-8"),
            zipfile.ZIP_DEFLATED,
        )

        for index, (image, archive_image_path) in enumerate(
            zip(volume.images, image_entry_paths(volume)), start=1
        ):
            page_name = f"page_{index:0{width}d}.xhtml"
            image_name = _page_image_reference(archive_image_path)
            add_bytes(
                archive,
                f"OEBPS/pages/{page_name}",
                _page_document(metadata, index, image, image_name).encode("utf-8"),
                zipfile.ZIP_DEFLATED,
            )
            add_file(archive, archive_image_path, image.source, zipfile.ZIP_STORED)
            if progress is not None:
                progress(index, total)


def validate_kepub(
    path: Path,
    volume: Volume,
    metadata: BookMetadata,
    direction: str,
    *,
    cover_index: int = 0,
) -> None:
    """Validate the publication structure against the inspected source volume."""
    _check_direction(direction)
    total = len(volume.images)
    if total == 0:
        raise ArchiveValidationError("Cannot validate an empty volume.")
    _check_cover_index(cover_index, total, ArchiveValidationError)
    width = max(4, len(str(total)))
    image_paths = image_entry_paths(volume)
    page_paths = [
        f"OEBPS/pages/page_{index:0{width}d}.xhtml" for index in range(1, total + 1)
    ]
    expected_entries = {
        "mimetype",
        CONTAINER_PATH,
        PACKAGE_PATH,
        NAVIGATION_PATH,
        STYLESHEET_PATH,
        *page_paths,
        *image_paths,
    }

    try:
        with zipfile.ZipFile(path) as archive:
            infos = archive.infolist()
            names = [info.filename for info in infos]
            if len(names) != len(set(names)):
                raise ArchiveValidationError(
                    "EPUB contains duplicate archive entry names."
                )
            if not infos:
                raise ArchiveValidationError("EPUB archive is empty.")
            if names[0] != "mimetype":
                raise ArchiveValidationError(
                    "EPUB 'mimetype' must be the first archive entry."
                )
            if infos[0].compress_type != zipfile.ZIP_STORED:
                raise ArchiveValidationError(
                    "EPUB 'mimetype' must be stored uncompressed."
                )
            if infos[0].extra:
                raise ArchiveValidationError(
                    "EPUB 'mimetype' must not have a ZIP extra field."
                )
            if archive.read("mimetype") != MIMETYPE_BYTES:
                raise ArchiveValidationError(
                    "EPUB 'mimetype' must be exactly 'application/epub+zip' "
                    "with no newline or BOM."
                )

            name_set = set(names)
            missing = sorted(expected_entries - name_set)
            unexpected = sorted(name_set - expected_entries)
            if missing:
                raise ArchiveValidationError(
                    f"EPUB is missing expected entries: {', '.join(missing)}."
                )
            if unexpected:
                raise ArchiveValidationError(
                    f"EPUB contains unexpected entries: {', '.join(unexpected)}."
                )

            bad_entry = archive.testzip()
            if bad_entry is not None:
                raise ArchiveValidationError(
                    f"EPUB entry '{bad_entry}' failed its CRC check."
                )

            _validate_container(archive)
            _validate_package(
                archive,
                volume,
                metadata,
                direction,
                width,
                image_paths,
                cover_index,
            )
            _validate_navigation(archive, volume, metadata, width)
            _validate_pages(archive, volume, metadata, width, image_paths)
    except ArchiveValidationError:
        raise
    except (OSError, RuntimeError, KeyError, zipfile.BadZipFile) as exc:
        raise ArchiveValidationError(f"Invalid EPUB archive '{path}': {exc}") from exc


def _check_direction(direction: str) -> None:
    if direction not in ("rtl", "ltr"):
        raise ValueError("Reading direction must be 'rtl' or 'ltr'.")


def _check_cover_index(
    cover_index: int, total: int, error_type: type[Exception]
) -> None:
    if (
        isinstance(cover_index, bool)
        or not isinstance(cover_index, int)
        or not 0 <= cover_index < total
    ):
        raise error_type(
            f"Cover index must be between 0 and {total - 1}; got {cover_index!r}."
        )


def _page_document(
    metadata: BookMetadata,
    page_number: int,
    image: ImageInfo,
    image_href: str,
) -> str:
    width = image.width
    height = image.height
    language = _escape(metadata.language)
    title = _escape(metadata.title)
    return f"""<?xml version="1.0" encoding="utf-8"?>
<!DOCTYPE html>
<html xmlns="{_XHTML_NS}" xml:lang="{language}" lang="{language}">
  <head>
    <meta charset="utf-8"/>
    <title>{title} - Page {page_number}</title>
    <meta name="viewport" content="width={width}, height={height}"/>
    <link rel="stylesheet" type="text/css" href="../styles/book.css"/>
  </head>
  <body>
    <div class="page">
      <svg xmlns="{_SVG_NS}" xmlns:xlink="{_XLINK_NS}" version="1.1" width="100%" height="100%" viewBox="0 0 {width} {height}" preserveAspectRatio="xMidYMid meet" class="page-image">
        <image width="{width}" height="{height}" href="{image_href}" xlink:href="{image_href}"/>
      </svg>
    </div>
  </body>
</html>
"""


def _book_language(language: str) -> str:
    return language.replace("_", "-").split("-", 1)[0].lower()


def chapter_display_name(name: str, language: str) -> str:
    """Keep folder names verbatim, optionally prefixing purely numeric names."""
    primary = _book_language(language)
    if name.isascii() and name.isdigit():
        if primary == "ja":
            return f"第{name}章"
        word = _CHAPTER_WORDS.get(primary, _CHAPTER_WORDS["en"])
        return f"{word} {name}"
    return name


def _page_display_name(language: str, page_number: int) -> str:
    word = _PAGE_WORDS.get(_book_language(language), _PAGE_WORDS["en"])
    return f"{word} {page_number}"


def _contents_label(language: str) -> str:
    return _CONTENTS_WORDS.get(_book_language(language), _CONTENTS_WORDS["en"])


def _toc_entries(volume: Volume, metadata: BookMetadata) -> list[tuple[str, str]]:
    """Return real TOC entries, each chapter linking to its first included page."""
    width = max(4, len(str(len(volume.images))))
    entries: list[tuple[str, str]] = []
    seen_chapters: set[str] = set()
    for index, image in enumerate(volume.images, start=1):
        href = f"pages/page_{index:0{width}d}.xhtml"
        if image.chapter is None:
            label = (
                metadata.title
                if not entries
                else _page_display_name(metadata.language, index)
            )
            entries.append((href, label))
        elif image.chapter not in seen_chapters:
            seen_chapters.add(image.chapter)
            entries.append(
                (href, chapter_display_name(image.chapter, metadata.language))
            )
    return entries


def _navigation_document(metadata: BookMetadata, volume: Volume) -> str:
    language = _escape(metadata.language)
    contents = _escape(_contents_label(metadata.language))
    items = "\n".join(
        f'        <li><a href="{href}">{_escape(label)}</a></li>'
        for href, label in _toc_entries(volume, metadata)
    )
    return f"""<?xml version="1.0" encoding="utf-8"?>
<!DOCTYPE html>
<html xmlns="{_XHTML_NS}" xmlns:epub="{_EPUB_NS}" xml:lang="{language}" lang="{language}">
  <head>
    <meta charset="utf-8"/>
    <title>{contents}</title>
  </head>
  <body>
    <nav epub:type="toc" id="toc">
      <h1>{contents}</h1>
      <ol>
{items}
      </ol>
    </nav>
  </body>
</html>
"""


def _package_document(
    metadata: BookMetadata,
    direction: str,
    volume: Volume,
    cover_index: int = 0,
) -> str:
    total = len(volume.images)
    width = max(4, len(str(total)))
    manifest_lines = [
        '    <item id="nav" href="nav.xhtml" media-type="application/xhtml+xml" properties="nav"/>',
        '    <item id="css" href="styles/book.css" media-type="text/css"/>',
    ]
    for index in range(1, total + 1):
        manifest_lines.append(
            f'    <item id="page-{index:0{width}d}" '
            f'href="pages/page_{index:0{width}d}.xhtml" '
            'media-type="application/xhtml+xml" properties="svg"/>'
        )
    for index, image in enumerate(volume.images, start=1):
        properties = ' properties="cover-image"' if index == cover_index + 1 else ""
        manifest_lines.append(
            f'    <item id="image-{index:0{width}d}" '
            f'href="images/image_{index:0{width}d}.{image.extension}" '
            f'media-type="{image.media_type}"{properties}/>'
        )

    spine_lines = [
        f'    <itemref idref="page-{index:0{width}d}"/>'
        for index in range(1, total + 1)
    ]
    cover_id = f"image-{cover_index + 1:0{width}d}"
    manifest_xml = "\n".join(manifest_lines)
    spine_xml = "\n".join(spine_lines)
    return f"""<?xml version="1.0" encoding="utf-8"?>
<package xmlns="{_OPF_NS}" version="3.0" unique-identifier="book-id" xml:lang="{_escape(metadata.language)}">
  <metadata xmlns:dc="{_DC_NS}">
    <dc:identifier id="book-id">{_escape(metadata.identifier)}</dc:identifier>
    <dc:title id="title">{_escape(metadata.title)}</dc:title>
    <dc:creator id="creator">{_escape(metadata.author)}</dc:creator>
    <dc:language>{_escape(metadata.language)}</dc:language>
    <meta property="dcterms:modified">{_escape(metadata.modified)}</meta>
    <meta property="belongs-to-collection" id="series">{_escape(metadata.series)}</meta>
    <meta refines="#series" property="collection-type">series</meta>
    <meta refines="#series" property="group-position">{metadata.series_position}</meta>
    <meta property="rendition:layout">pre-paginated</meta>
    <meta property="rendition:spread">none</meta>
    <meta name="cover" content="{cover_id}"/>
  </metadata>
  <manifest>
{manifest_xml}
  </manifest>
  <spine page-progression-direction="{direction}">
{spine_xml}
  </spine>
</package>
"""


def _escape(value: str) -> str:
    return _xml_escape(value, {'"': "&quot;", "'": "&apos;"})


def _page_image_reference(archive_path: str) -> str:
    return "../" + archive_path.removeprefix("OEBPS/")


def _parse_xml(archive: zipfile.ZipFile, name: str) -> ElementTree.Element:
    try:
        return ElementTree.fromstring(archive.read(name))
    except ElementTree.ParseError as exc:
        raise ArchiveValidationError(
            f"EPUB resource '{name}' is not well-formed XML: {exc}"
        ) from exc
    except KeyError as exc:
        raise ArchiveValidationError(f"EPUB resource '{name}' is missing.") from exc


def _validate_container(archive: zipfile.ZipFile) -> None:
    root = _parse_xml(archive, CONTAINER_PATH)
    if root.tag != f"{{{_CONTAINER_NS}}}container" or root.get("version") != "1.0":
        raise ArchiveValidationError(
            "META-INF/container.xml has an invalid container element."
        )
    rootfiles = root.findall(
        f"{{{_CONTAINER_NS}}}rootfiles/{{{_CONTAINER_NS}}}rootfile"
    )
    if len(rootfiles) != 1:
        raise ArchiveValidationError(
            "META-INF/container.xml must declare one package document."
        )
    rootfile = rootfiles[0]
    if (
        rootfile.get("full-path") != PACKAGE_PATH
        or rootfile.get("media-type") != "application/oebps-package+xml"
    ):
        raise ArchiveValidationError(
            "META-INF/container.xml points to the wrong package document."
        )


def _validate_package(
    archive: zipfile.ZipFile,
    volume: Volume,
    metadata: BookMetadata,
    direction: str,
    width: int,
    image_paths: tuple[str, ...],
    cover_index: int = 0,
) -> None:
    total = len(volume.images)
    root = _parse_xml(archive, PACKAGE_PATH)
    if root.tag != f"{{{_OPF_NS}}}package" or root.get("version") != "3.0":
        raise ArchiveValidationError("content.opf is not an EPUB 3 package document.")

    unique_id = root.get("unique-identifier")
    metadata_element = _child(root, "metadata")
    identifier = _child(metadata_element, "identifier", _DC_NS)
    if (
        not unique_id
        or identifier.get("id") != unique_id
        or identifier.text != metadata.identifier
    ):
        raise ArchiveValidationError(
            "The EPUB identifier is missing or does not match its metadata."
        )

    _expect_text(metadata_element, "title", metadata.title, _DC_NS)
    _expect_text(metadata_element, "creator", metadata.author, _DC_NS)
    _expect_text(metadata_element, "language", metadata.language, _DC_NS)

    metas = metadata_element.findall(f"{{{_OPF_NS}}}meta")

    def properties(
        property_name: str, refines: str | None = None
    ) -> list[ElementTree.Element]:
        return [
            meta
            for meta in metas
            if meta.get("property") == property_name
            and (refines is None or meta.get("refines") == refines)
        ]

    modified = properties("dcterms:modified")
    if (
        len(modified) != 1
        or modified[0].text != metadata.modified
        or not _MODIFIED_PATTERN.fullmatch(modified[0].text or "")
    ):
        raise ArchiveValidationError(
            "The dcterms:modified timestamp is missing or invalid."
        )

    layout = properties("rendition:layout")
    spread = properties("rendition:spread")
    if len(layout) != 1 or layout[0].text != "pre-paginated":
        raise ArchiveValidationError(
            "The publication is not declared as pre-paginated."
        )
    if len(spread) != 1 or spread[0].text != "none":
        raise ArchiveValidationError(
            "The publication must declare rendition:spread as 'none'."
        )

    collections = properties("belongs-to-collection")
    if len(collections) != 1 or collections[0].text != metadata.series:
        raise ArchiveValidationError(
            "The belongs-to-collection series metadata is missing."
        )
    collection_id = collections[0].get("id")
    if not collection_id:
        raise ArchiveValidationError(
            "The series collection needs an id for its refinements."
        )
    collection_type = properties("collection-type", f"#{collection_id}")
    position = properties("group-position", f"#{collection_id}")
    if len(collection_type) != 1 or collection_type[0].text != "series":
        raise ArchiveValidationError(
            "The collection-type refinement must identify a series."
        )
    if len(position) != 1 or position[0].text != str(metadata.series_position):
        raise ArchiveValidationError(
            "The group-position refinement does not match the volume."
        )

    manifest = _child(root, "manifest")
    items = manifest.findall(f"{{{_OPF_NS}}}item")
    expected_ids = (
        {"nav", "css"}
        | {f"page-{index:0{width}d}" for index in range(1, total + 1)}
        | {f"image-{index:0{width}d}" for index in range(1, total + 1)}
    )
    if (
        len(items) != len(expected_ids)
        or {item.get("id") for item in items} != expected_ids
    ):
        raise ArchiveValidationError(
            "The EPUB manifest does not contain the expected resources."
        )
    manifest_by_id = {item.get("id"): item for item in items}
    if len(manifest_by_id) != len(items):
        raise ArchiveValidationError("The EPUB manifest contains duplicate item ids.")

    _expect_item(manifest_by_id["nav"], "nav.xhtml", "application/xhtml+xml", {"nav"})
    _expect_item(manifest_by_id["css"], "styles/book.css", "text/css", set())
    for index in range(1, total + 1):
        page_id = f"page-{index:0{width}d}"
        _expect_item(
            manifest_by_id[page_id],
            f"pages/page_{index:0{width}d}.xhtml",
            "application/xhtml+xml",
            {"svg"},
        )
        image_id = f"image-{index:0{width}d}"
        image = volume.images[index - 1]
        _expect_item(
            manifest_by_id[image_id],
            f"images/image_{index:0{width}d}.{image.extension}",
            image.media_type,
            {"cover-image"} if index == cover_index + 1 else set(),
        )

    cover_items = [
        item
        for item in items
        if "cover-image" in (item.get("properties") or "").split()
    ]
    cover_id = f"image-{cover_index + 1:0{width}d}"
    if len(cover_items) != 1 or cover_items[0].get("id") != cover_id:
        raise ArchiveValidationError("Exactly one cover-image declaration is required.")
    legacy_cover = [meta for meta in metas if meta.get("name") == "cover"]
    if len(legacy_cover) != 1 or legacy_cover[0].get("content") != cover_id:
        raise ArchiveValidationError(
            "The legacy cover declaration does not identify the cover image."
        )

    spine = _child(root, "spine")
    if spine.get("page-progression-direction") != direction:
        raise ArchiveValidationError(
            f"Spine page-progression-direction must be '{direction}'."
        )
    itemrefs = spine.findall(f"{{{_OPF_NS}}}itemref")
    expected_idrefs = [f"page-{index:0{width}d}" for index in range(1, total + 1)]
    if [itemref.get("idref") for itemref in itemrefs] != expected_idrefs:
        raise ArchiveValidationError(
            "Spine items are missing, duplicated, or not in source page order."
        )
    if any(itemref.get("linear", "yes") != "yes" for itemref in itemrefs):
        raise ArchiveValidationError("Every manga page must be a linear spine item.")
    for index, archive_image_path in enumerate(image_paths, start=1):
        info = archive.getinfo(archive_image_path)
        expected_size = volume.images[index - 1].byte_size
        if info.file_size != expected_size or info.compress_type != zipfile.ZIP_STORED:
            raise ArchiveValidationError(
                f"Archived image '{archive_image_path}' is not the inspected, stored source image."
            )


def _validate_navigation(
    archive: zipfile.ZipFile,
    volume: Volume,
    metadata: BookMetadata,
    width: int,
) -> None:
    root = _parse_xml(archive, NAVIGATION_PATH)
    if root.tag != f"{{{_XHTML_NS}}}html":
        raise ArchiveValidationError("nav.xhtml is not an XHTML document.")
    toc_navs = [
        element
        for element in root.iter(f"{{{_XHTML_NS}}}nav")
        if "toc" in ((element.get(f"{{{_EPUB_NS}}}type") or "").split())
    ]
    if len(toc_navs) != 1:
        raise ArchiveValidationError(
            "nav.xhtml must contain exactly one toc nav element."
        )
    links = toc_navs[0].findall(f".//{{{_XHTML_NS}}}a")
    expected = _toc_entries(volume, metadata)
    actual = [(link.get("href"), link.text or "") for link in links]
    if actual != expected:
        raise ArchiveValidationError(
            "The table of contents does not match the volume's pages and chapters."
        )
    for link, _label in zip(links, expected):
        href = link.get("href")
        if not href or href.startswith(("/", "http:", "https:")):
            raise ArchiveValidationError(
                "The navigation document contains an invalid link."
            )
        if f"OEBPS/{href}" not in archive.namelist():
            raise ArchiveValidationError(
                f"The navigation document links to missing resource '{href}'."
            )


def _validate_pages(
    archive: zipfile.ZipFile,
    volume: Volume,
    metadata: BookMetadata,
    width: int,
    image_paths: tuple[str, ...],
) -> None:
    languages = {metadata.language}
    linked_images: set[str] = set()
    for index, (image, archive_image_path) in enumerate(
        zip(volume.images, image_paths), start=1
    ):
        page_path = f"OEBPS/pages/page_{index:0{width}d}.xhtml"
        root = _parse_xml(archive, page_path)
        if root.tag != f"{{{_XHTML_NS}}}html":
            raise ArchiveValidationError(f"'{page_path}' is not an XHTML document.")
        if root.get("lang") not in languages or root.get(_XML_LANG) not in languages:
            raise ArchiveValidationError(
                f"'{page_path}' has an unexpected language declaration."
            )
        head = root.find(f"{{{_XHTML_NS}}}head")
        if head is None:
            raise ArchiveValidationError(f"'{page_path}' is missing its head element.")
        viewports = [
            element
            for element in head.findall(f"{{{_XHTML_NS}}}meta")
            if element.get("name") == "viewport"
        ]
        expected_viewport = f"width={image.width}, height={image.height}"
        if len(viewports) != 1 or viewports[0].get("content") != expected_viewport:
            raise ArchiveValidationError(
                f"'{page_path}' viewport does not match its image dimensions."
            )

        svgs = root.findall(f".//{{{_SVG_NS}}}svg")
        svg_images = root.findall(f".//{{{_SVG_NS}}}image")
        if len(svgs) != 1 or len(svg_images) != 1:
            raise ArchiveValidationError(
                f"'{page_path}' must contain exactly one SVG image for its page."
            )
        svg = svgs[0]
        view_box = _parse_view_box(svg.get("viewBox"))
        if view_box != (0, 0, image.width, image.height):
            raise ArchiveValidationError(
                f"'{page_path}' SVG viewBox does not match the actual image dimensions."
            )
        if svg.get("preserveAspectRatio") != "xMidYMid meet":
            raise ArchiveValidationError(
                f"'{page_path}' must scale the complete image without distortion."
            )

        image_element = svg_images[0]
        if image_element.get("width") != str(image.width) or image_element.get(
            "height"
        ) != str(image.height):
            raise ArchiveValidationError(
                f"'{page_path}' image dimensions do not match the inspected image."
            )
        expected_href = _page_image_reference(archive_image_path)
        plain_href = image_element.get("href")
        xlink_href = image_element.get(f"{{{_XLINK_NS}}}href")
        if plain_href not in (None, expected_href) or xlink_href not in (
            None,
            expected_href,
        ):
            raise ArchiveValidationError(
                f"'{page_path}' references the wrong image or an external resource."
            )
        if plain_href is None and xlink_href is None:
            raise ArchiveValidationError(f"'{page_path}' does not reference its image.")
        if expected_href in linked_images:
            raise ArchiveValidationError(
                "An image is referenced by more than one page."
            )
        linked_images.add(expected_href)
        if any(
            root.findall(f".//{{{namespace}}}script")
            for namespace in (_XHTML_NS, _SVG_NS)
        ):
            raise ArchiveValidationError(f"'{page_path}' must not contain scripts.")


def _child(
    parent: ElementTree.Element,
    local_name: str,
    namespace: str = _OPF_NS,
) -> ElementTree.Element:
    element = parent.find(f"{{{namespace}}}{local_name}")
    if element is None:
        raise ArchiveValidationError(f"The package document is missing '{local_name}'.")
    return element


def _expect_text(
    metadata_element: ElementTree.Element,
    local_name: str,
    expected: str,
    namespace: str = _OPF_NS,
) -> None:
    element = metadata_element.find(f"{{{namespace}}}{local_name}")
    if element is None or element.text != expected:
        raise ArchiveValidationError(
            f"EPUB metadata '{local_name}' does not match the intended value."
        )


def _expect_item(
    item: ElementTree.Element,
    href: str,
    media_type: str,
    properties: set[str],
) -> None:
    actual_properties = set((item.get("properties") or "").split())
    if (
        item.get("href") != href
        or item.get("media-type") != media_type
        or actual_properties != properties
    ):
        raise ArchiveValidationError(
            f"Manifest item '{item.get('id')}' has an unexpected reference, type, or properties."
        )


def _parse_view_box(value: str | None) -> tuple[int, int, int, int] | None:
    if value is None:
        return None
    parts = value.split()
    if len(parts) != 4:
        return None
    try:
        first, second, third, fourth = (int(part) for part in parts)
        return first, second, third, fourth
    except ValueError:
        return None
