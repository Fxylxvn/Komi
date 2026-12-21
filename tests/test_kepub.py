"""Structural, metadata, ordering, and lossless-preservation tests for KEPUB."""

from __future__ import annotations

import zipfile
from datetime import datetime, timezone
from hashlib import sha256
from pathlib import Path
from uuid import UUID
from xml.etree import ElementTree

import pytest

from core.archive import ArchiveValidationError
from core.kepub import (
    CONTAINER_PATH,
    MIMETYPE,
    NAVIGATION_PATH,
    PACKAGE_PATH,
    STYLESHEET_PATH,
    build_kepub,
    image_entry_paths,
    validate_kepub,
)
from core.metadata import create_book_metadata
from core.scanner import Volume

OPF = "http://www.idpf.org/2007/opf"
DC = "http://purl.org/dc/elements/1.1/"
XHTML = "http://www.w3.org/1999/xhtml"
SVG_NS = "http://www.w3.org/2000/svg"
XLINK = "http://www.w3.org/1999/xlink"
EPUB = "http://www.idpf.org/2007/ops"
CONTAINER = "urn:oasis:names:tc:opendocument:xmlns:container"
NS = {
    "opf": OPF,
    "dc": DC,
    "x": XHTML,
    "svg": SVG_NS,
    "epub": EPUB,
    "container": CONTAINER,
}


@pytest.fixture
def kepub_path(
    tmp_path: Path,
    scanned_sample: Volume,
    sample_metadata,
) -> Path:
    path = tmp_path / "out" / "book.kepub.epub"
    path.parent.mkdir()
    build_kepub(path, scanned_sample, sample_metadata, "rtl")
    return path


def _xml(archive: zipfile.ZipFile, name: str) -> ElementTree.Element:
    return ElementTree.fromstring(archive.read(name))


def _manifest(archive: zipfile.ZipFile) -> dict[str, ElementTree.Element]:
    root = _xml(archive, PACKAGE_PATH)
    return {
        item.get("id", ""): item
        for item in root.findall(f"{{{OPF}}}manifest/{{{OPF}}}item")
    }


def _spine_ids(archive: zipfile.ZipFile) -> list[str]:
    root = _xml(archive, PACKAGE_PATH)
    return [
        itemref.get("idref", "")
        for itemref in root.findall(f"{{{OPF}}}spine/{{{OPF}}}itemref")
    ]


def _page_image_hrefs(archive: zipfile.ZipFile) -> list[str]:
    manifest = _manifest(archive)
    hrefs: list[str] = []
    for idref in _spine_ids(archive):
        page = _xml(archive, f"OEBPS/{manifest[idref].get('href')}")
        image = page.find(f".//{{{SVG_NS}}}image")
        assert image is not None
        hrefs.append(image.get("href", ""))
    return hrefs


def _copy_with_edits(
    source: Path,
    destination: Path,
    *,
    edits: dict[str, bytes] | None = None,
    remove: set[str] | None = None,
    extra: dict[str, bytes] | None = None,
    mimetype_compression: int | None = None,
) -> Path:
    edits = edits or {}
    remove = remove or set()
    extra = extra or {}
    with (
        zipfile.ZipFile(source) as original,
        zipfile.ZipFile(destination, "w") as changed,
    ):
        for info in original.infolist():
            if info.filename in remove:
                continue
            new_info = zipfile.ZipInfo(info.filename, date_time=info.date_time)
            new_info.compress_type = info.compress_type
            new_info.external_attr = info.external_attr
            if info.filename == "mimetype" and mimetype_compression is not None:
                new_info.compress_type = mimetype_compression
            changed.writestr(
                new_info, edits.get(info.filename, original.read(info.filename))
            )
        for name, data in extra.items():
            changed.writestr(name, data)
    return destination


def test_epub_mimetype_is_first_exact_and_stored(kepub_path: Path) -> None:
    with zipfile.ZipFile(kepub_path) as archive:
        infos = archive.infolist()
        assert infos[0].filename == "mimetype"
        assert infos[0].compress_type == zipfile.ZIP_STORED
        assert infos[0].extra == b""
        assert (
            archive.read("mimetype")
            == MIMETYPE.encode("ascii")
            == b"application/epub+zip"
        )
        assert archive.testzip() is None
        assert len(infos) == len(archive.namelist())
        assert len(infos) == len(set(archive.namelist()))


def test_container_points_to_a_valid_epub3_package(kepub_path: Path) -> None:
    with zipfile.ZipFile(kepub_path) as archive:
        container = _xml(archive, CONTAINER_PATH)
        assert container.tag == f"{{{CONTAINER}}}container"
        rootfiles = container.findall(
            f"{{{CONTAINER}}}rootfiles/{{{CONTAINER}}}rootfile"
        )
        assert len(rootfiles) == 1
        assert rootfiles[0].get("full-path") == PACKAGE_PATH
        assert rootfiles[0].get("media-type") == "application/oebps-package+xml"

        package = _xml(archive, PACKAGE_PATH)
        assert package.tag == f"{{{OPF}}}package"
        assert package.get("version") == "3.0"
        assert package.get("unique-identifier") == "book-id"


def test_required_metadata_collection_refinements_and_rendition(
    kepub_path: Path, sample_metadata
) -> None:
    with zipfile.ZipFile(kepub_path) as archive:
        package = _xml(archive, PACKAGE_PATH)
        metadata = package.find(f"{{{OPF}}}metadata")
        assert metadata is not None

        identifier = metadata.find(f"{{{DC}}}identifier")
        assert identifier is not None
        assert identifier.get("id") == package.get("unique-identifier")
        assert identifier.text == sample_metadata.identifier
        assert UUID(identifier.text.removeprefix("urn:uuid:"))
        assert metadata.findtext(f"{{{DC}}}title") == "Berserk - Tom 01"
        assert metadata.findtext(f"{{{DC}}}creator") == "Kentaro Miura"
        assert metadata.findtext(f"{{{DC}}}language") == "pl"

        metas = metadata.findall(f"{{{OPF}}}meta")

        def texts(property_name: str, refines: str | None = None) -> list[str]:
            return [
                meta.text or ""
                for meta in metas
                if meta.get("property") == property_name
                and (refines is None or meta.get("refines") == refines)
            ]

        assert texts("dcterms:modified") == [sample_metadata.modified]
        assert texts("rendition:layout") == ["pre-paginated"]
        assert texts("rendition:spread") == ["none"]
        collection = next(
            meta for meta in metas if meta.get("property") == "belongs-to-collection"
        )
        assert collection.text == "Berserk"
        collection_id = collection.get("id")
        assert collection_id
        assert texts("collection-type", f"#{collection_id}") == ["series"]
        assert texts("group-position", f"#{collection_id}") == ["1"]


def test_cover_is_declared_once_and_is_the_first_spine_page(kepub_path: Path) -> None:
    with zipfile.ZipFile(kepub_path) as archive:
        manifest = _manifest(archive)
        cover_items = [
            item
            for item in manifest.values()
            if "cover-image" in (item.get("properties") or "").split()
        ]
        assert len(cover_items) == 1
        assert cover_items[0].get("id") == "image-0001"
        assert cover_items[0].get("href") == "images/image_0001.jpg"

        package = _xml(archive, PACKAGE_PATH)
        legacy_cover = [
            meta
            for meta in package.findall(f"{{{OPF}}}metadata/{{{OPF}}}meta")
            if meta.get("name") == "cover"
        ]
        assert len(legacy_cover) == 1
        assert legacy_cover[0].get("content") == "image-0001"

        spine_ids = _spine_ids(archive)
        assert len(spine_ids) == 4
        assert spine_ids == ["page-0001", "page-0002", "page-0003", "page-0004"]
        assert "nav" not in spine_ids
        hrefs = _page_image_hrefs(archive)
        assert hrefs[0] == "../images/image_0001.jpg"
        assert hrefs.count("../images/image_0001.jpg") == 1
        assert (
            len(
                [
                    name
                    for name in archive.namelist()
                    if name.startswith("OEBPS/images/")
                ]
            )
            == 4
        )
        assert not any("cover" in name.lower() for name in archive.namelist())


def test_manifest_references_exist_and_spine_follows_natural_source_order(
    kepub_path: Path, scanned_sample: Volume
) -> None:
    with zipfile.ZipFile(kepub_path) as archive:
        manifest = _manifest(archive)
        names = set(archive.namelist())
        manifest_paths = {f"OEBPS/{item.get('href')}" for item in manifest.values()}
        assert len(manifest_paths) == len(manifest)
        assert manifest_paths <= names
        assert manifest_paths == names - {
            "mimetype",
            CONTAINER_PATH,
            PACKAGE_PATH,
        }
        assert manifest["nav"].get("properties") == "nav"
        assert manifest["nav"].get("href") == "nav.xhtml"
        assert all(
            "svg" in (manifest[f"page-{index:04d}"].get("properties") or "").split()
            for index in range(1, 5)
        )

        spine_ids = _spine_ids(archive)
        assert [manifest[idref].get("href") for idref in spine_ids] == [
            "pages/page_0001.xhtml",
            "pages/page_0002.xhtml",
            "pages/page_0003.xhtml",
            "pages/page_0004.xhtml",
        ]
        assert _page_image_hrefs(archive) == [
            "../" + path.removeprefix("OEBPS/")
            for path in image_entry_paths(scanned_sample)
        ]
        assert [image.source.name for image in scanned_sample.images] == [
            "1.jpg",
            "2.PNG",
            "3.jpg",
            "10.JPEG",
        ]


@pytest.mark.parametrize("direction", ["rtl", "ltr"])
def test_reading_direction_changes_progression_not_page_order(
    tmp_path: Path, scanned_sample: Volume, sample_metadata, direction: str
) -> None:
    path = tmp_path / f"{direction}.kepub.epub"
    build_kepub(path, scanned_sample, sample_metadata, direction)
    with zipfile.ZipFile(path) as archive:
        spine = _xml(archive, PACKAGE_PATH).find(f"{{{OPF}}}spine")
        assert spine is not None
        assert spine.get("page-progression-direction") == direction
        assert _spine_ids(archive) == [
            "page-0001",
            "page-0002",
            "page-0003",
            "page-0004",
        ]
        assert _page_image_hrefs(archive) == [
            "../images/image_0001.jpg",
            "../images/image_0002.png",
            "../images/image_0003.jpg",
            "../images/image_0004.jpg",
        ]
    validate_kepub(path, scanned_sample, sample_metadata, direction)


def test_viewport_svg_css_and_page_wrapper_preserve_complete_dimensions(
    kepub_path: Path, scanned_sample: Volume
) -> None:
    with zipfile.ZipFile(kepub_path) as archive:
        for index, image in enumerate(scanned_sample.images, start=1):
            page = _xml(archive, f"OEBPS/pages/page_{index:04d}.xhtml")
            viewports = [
                meta
                for meta in page.findall(f".//{{{XHTML}}}meta")
                if meta.get("name") == "viewport"
            ]
            assert len(viewports) == 1
            assert viewports[0].get("content") == (
                f"width={image.width}, height={image.height}"
            )

            svgs = page.findall(f".//{{{SVG_NS}}}svg")
            images = page.findall(f".//{{{SVG_NS}}}image")
            assert len(svgs) == 1 and len(images) == 1
            assert svgs[0].get("viewBox") == f"0 0 {image.width} {image.height}"
            assert svgs[0].get("preserveAspectRatio") == "xMidYMid meet"
            assert svgs[0].get("width") == "100%"
            assert svgs[0].get("height") == "100%"
            assert images[0].get("width") == str(image.width)
            assert images[0].get("height") == str(image.height)
            assert images[0].get("href") == images[0].get(f"{{{XLINK}}}href")

        assert scanned_sample.images[1].width > scanned_sample.images[1].height
        assert scanned_sample.images[1].height == 120
        css = archive.read(STYLESHEET_PATH).decode("utf-8")
        assert "margin: 0;" in css
        assert "padding: 0;" in css
        assert "width: 100%;" in css
        assert "height: 100%;" in css
        assert "overflow: hidden;" in css
        assert "object-fit: cover" not in css
        assert "transform:" not in css


def test_every_source_image_is_stored_once_with_identical_sha256(
    kepub_path: Path, scanned_sample: Volume
) -> None:
    with zipfile.ZipFile(kepub_path) as archive:
        infos = {info.filename: info for info in archive.infolist()}
        image_paths = [
            name for name in archive.namelist() if name.startswith("OEBPS/images/")
        ]
        assert image_paths == list(image_entry_paths(scanned_sample))
        assert len(image_paths) == len(scanned_sample.images) == 4
        for archive_name, image in zip(image_paths, scanned_sample.images):
            original_hash = sha256(image.source.read_bytes()).hexdigest()
            archived_hash = sha256(archive.read(archive_name)).hexdigest()
            assert archived_hash == original_hash
            assert infos[archive_name].file_size == image.source.stat().st_size
            assert infos[archive_name].compress_type == zipfile.ZIP_STORED


def test_pages_contain_no_scripts_or_external_resources(kepub_path: Path) -> None:
    with zipfile.ZipFile(kepub_path) as archive:
        page_names = [
            name for name in archive.namelist() if name.startswith("OEBPS/pages/")
        ]
        assert len(page_names) == 4
        referenced_images: list[str] = []
        for name in page_names:
            root = _xml(archive, name)
            assert root.findall(f".//{{{XHTML}}}script") == []
            assert root.findall(f".//{{{SVG_NS}}}script") == []
            assert root.findall(f".//{{{XHTML}}}iframe") == []
            for element in root.iter():
                for attribute, value in element.attrib.items():
                    if attribute.endswith("href"):
                        assert not value.startswith(("http:", "https:", "//"))
                        assert value == "../styles/book.css" or value.startswith(
                            "../images/"
                        )
            referenced_images.extend(
                element.get("href", "")
                for element in root.findall(f".//{{{SVG_NS}}}image")
            )
        assert len(referenced_images) == len(set(referenced_images)) == 4
        navigation = archive.read(NAVIGATION_PATH).decode("utf-8")
        assert 'epub:type="toc"' in navigation
        assert "script" not in navigation.lower()
        assert "http://" not in archive.read(STYLESHEET_PATH).decode("utf-8")
        assert "url(" not in archive.read(STYLESHEET_PATH).decode("utf-8")


def test_xml_escaping_and_unicode_metadata_round_trip(
    tmp_path: Path, scanned_sample: Volume
) -> None:
    metadata = create_book_metadata(
        series='Żółć & <Saga> "三浦"',
        author="Kentaro Miura & <Co> 'X'",
        language="ja",
        volume=3,
        title_template="{series} — {volume:02}",
        book_id=UUID("aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"),
        modified=datetime(2026, 2, 3, 4, 5, 6, tzinfo=timezone.utc),
    )
    path = tmp_path / "unicode.kepub.epub"
    build_kepub(path, scanned_sample, metadata, "ltr")
    validate_kepub(path, scanned_sample, metadata, "ltr")

    with zipfile.ZipFile(path) as archive:
        package = _xml(archive, PACKAGE_PATH)
        assert package.findtext(f"{{{OPF}}}metadata/{{{DC}}}title") == metadata.title
        assert package.findtext(f"{{{OPF}}}metadata/{{{DC}}}creator") == metadata.author
        assert package.findtext(f"{{{OPF}}}metadata/{{{DC}}}language") == "ja"
        collection = package.find(
            f"{{{OPF}}}metadata/{{{OPF}}}meta[@property='belongs-to-collection']"
        )
        assert collection is not None and collection.text == metadata.series
        navigation = _xml(archive, NAVIGATION_PATH)
        assert navigation.findtext(f".//{{{XHTML}}}a") == metadata.title
        for name in archive.namelist():
            if (
                name.endswith(".xhtml")
                or name.endswith(".opf")
                or name.endswith(".xml")
            ):
                ElementTree.fromstring(archive.read(name))


@pytest.mark.parametrize(
    "mutation",
    ["missing-page", "viewport", "image-bytes", "extra-entry", "mimetype-compression"],
)
def test_validator_rejects_broken_archive_structures(
    kepub_path: Path,
    scanned_sample: Volume,
    sample_metadata,
    tmp_path: Path,
    mutation: str,
) -> None:
    target = tmp_path / f"broken-{mutation}.epub"
    if mutation == "missing-page":
        _copy_with_edits(kepub_path, target, remove={"OEBPS/pages/page_0002.xhtml"})
    elif mutation == "viewport":
        page_name = "OEBPS/pages/page_0001.xhtml"
        with zipfile.ZipFile(kepub_path) as archive:
            original = archive.read(page_name)
        _copy_with_edits(
            kepub_path,
            target,
            edits={
                page_name: original.replace(
                    b"width=120, height=180", b"width=121, height=180"
                )
            },
        )
    elif mutation == "image-bytes":
        image_name = "OEBPS/images/image_0002.png"
        with zipfile.ZipFile(kepub_path) as archive:
            original = archive.read(image_name)
        _copy_with_edits(kepub_path, target, edits={image_name: original + b"altered"})
    elif mutation == "extra-entry":
        _copy_with_edits(kepub_path, target, extra={"OEBPS/unexpected.txt": b"extra"})
    else:
        _copy_with_edits(
            kepub_path,
            target,
            mimetype_compression=zipfile.ZIP_DEFLATED,
        )

    with pytest.raises(ArchiveValidationError):
        validate_kepub(target, scanned_sample, sample_metadata, "rtl")
