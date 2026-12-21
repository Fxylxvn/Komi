"""Tests for the temporary argparse command-line interface."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import gui
from main import main

PROJECT_ROOT = Path(__file__).resolve().parents[1]
REQUIRED_HELP_FLAGS = (
    "--batch",
    "--series",
    "--author",
    "--language",
    "--start-volume",
    "--title-template",
    "--direction",
    "--format",
    "--output",
    "--verify",
    "--overwrite",
    "--help",
)


def test_cli_single_volume_reports_success_and_sizes(
    sample_volume: Path, tmp_path: Path, capsys
) -> None:
    output = tmp_path / "out"

    exit_code = main(
        [
            str(sample_volume),
            "--series",
            "Berserk",
            "--author",
            "Kentaro Miura",
            "--output",
            str(output),
            "--verify",
        ]
    )

    captured = capsys.readouterr()
    assert exit_code == 0
    assert (output / "Berserk - Tom 01.kepub.epub").is_file()
    assert "Converted: 1; Skipped: 0; Failed: 0" in captured.out
    assert "SHA-256 verification: passed for every image" in captured.out
    assert "Total input image size" in captured.out
    assert "Final output location:" in captured.out
    assert "Total elapsed time:" in captured.out
    assert captured.err == ""


def test_cli_batch_cbz_uses_start_volume_and_custom_template(
    make_volume, tmp_path: Path, capsys
) -> None:
    collection = tmp_path / "collection"
    make_volume("Tom 1", root=collection)
    make_volume("Tom 2", root=collection)
    output = tmp_path / "out"

    exit_code = main(
        [
            str(collection),
            "--batch",
            "--series",
            "Berserk",
            "--author",
            "Kentaro Miura",
            "--language",
            "pl",
            "--start-volume",
            "5",
            "--title-template",
            "{series} Vol. {volume:02}",
            "--direction",
            "ltr",
            "--format",
            "cbz",
            "--output",
            str(output),
        ]
    )

    captured = capsys.readouterr()
    assert exit_code == 0
    assert sorted(path.name for path in output.iterdir()) == [
        "Berserk Vol. 05.cbz",
        "Berserk Vol. 06.cbz",
    ]
    assert "Converted: 2; Skipped: 0; Failed: 0" in captured.out
    assert captured.err == ""


def test_cli_invalid_template_is_an_actionable_error(
    sample_volume: Path, tmp_path: Path, capsys
) -> None:
    output = tmp_path / "out"

    exit_code = main(
        [
            str(sample_volume),
            "--series",
            "Berserk",
            "--author",
            "Kentaro Miura",
            "--title-template",
            "{publisher}",
            "--output",
            str(output),
        ]
    )

    captured = capsys.readouterr()
    assert exit_code == 1
    assert "Error:" in captured.err
    assert "Unsupported title field" in captured.err
    assert not output.exists()


def test_cli_returns_nonzero_when_one_batch_volume_fails(
    make_volume, tmp_path: Path, capsys
) -> None:
    collection = tmp_path / "collection"
    make_volume("Tom 1", root=collection)
    (collection / "Tom 2").mkdir()
    make_volume("Tom 3", root=collection)
    output = tmp_path / "out"

    exit_code = main(
        [
            str(collection),
            "--batch",
            "--series",
            "Berserk",
            "--author",
            "Kentaro Miura",
            "--output",
            str(output),
        ]
    )

    captured = capsys.readouterr()
    assert exit_code == 1
    assert "Converted: 2; Skipped: 0; Failed: 1" in captured.out
    assert "Failed volume 2:" in captured.out
    assert "contains no supported images" in captured.out
    assert not (output / "Berserk - Tom 02.kepub.epub").exists()
    assert (output / "Berserk - Tom 03.kepub.epub").is_file()


def test_cli_skips_existing_outputs_unless_overwrite_is_explicit(
    sample_volume: Path, tmp_path: Path, capsys
) -> None:
    output = tmp_path / "out"
    arguments = [
        str(sample_volume),
        "--series",
        "Berserk",
        "--author",
        "Kentaro Miura",
        "--output",
        str(output),
    ]

    assert main(arguments) == 0
    capsys.readouterr()
    original = (output / "Berserk - Tom 01.kepub.epub").read_bytes()

    assert main(arguments) == 0
    skipped_output = capsys.readouterr().out
    assert "Skipped volume 1:" in skipped_output
    assert "Converted: 0; Skipped: 1; Failed: 0" in skipped_output
    assert (output / "Berserk - Tom 01.kepub.epub").read_bytes() == original

    assert main(arguments + ["--overwrite"]) == 0
    overwritten_output = capsys.readouterr().out
    assert "Converted: 1; Skipped: 0; Failed: 0" in overwritten_output
    assert (output / "Berserk - Tom 01.kepub.epub").is_file()


def test_cli_reports_missing_input_without_a_traceback(tmp_path: Path, capsys) -> None:
    exit_code = main(
        [
            str(tmp_path / "missing"),
            "--series",
            "Berserk",
            "--author",
            "Kentaro Miura",
            "--output",
            str(tmp_path / "out"),
        ]
    )

    captured = capsys.readouterr()
    assert exit_code == 1
    assert "Error: Input directory does not exist" in captured.err
    assert "Traceback" not in captured.err


def test_main_script_help_is_available_in_a_real_subprocess() -> None:
    completed = subprocess.run(
        [sys.executable, str(PROJECT_ROOT / "main.py"), "--help"],
        cwd=PROJECT_ROOT,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )

    assert completed.returncode == 0
    for flag in REQUIRED_HELP_FLAGS:
        assert flag in completed.stdout
    assert "lossless" in completed.stdout
    assert completed.stderr == ""


def test_no_argument_entry_point_dispatches_to_the_desktop_gui(monkeypatch) -> None:
    called = []

    def fake_gui_main() -> int:
        called.append(True)
        return 0

    monkeypatch.setattr(gui, "main", fake_gui_main)

    assert main([]) == 0
    assert called == [True]
