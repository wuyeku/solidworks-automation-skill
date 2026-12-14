from types import SimpleNamespace

import pytest

from scripts import sw_drawing_flat_existing as flat


def test_automatic_selection_uses_smallest_installed_readable_format(monkeypatch):
    choices = []

    def plan(dimensions, bounds, paper, scale, *args):
        choices.append((paper, scale))
        return {"conflicts": ["title reservation"] if paper == flat.PAPER_MM["A4"] else []}

    monkeypatch.setattr(flat, "arrange_dimensions", plan)
    paper, scale, layout = flat._choose_paper(
        (0, 0, 110, 100), [], [], available_formats={"A4": "a4", "A3": "a3", "A1": "a1"})
    assert (paper, scale, layout["conflicts"]) == ("A3", 2., [])
    assert all(size != flat.PAPER_MM["A0"] and ratio >= 1 for size, ratio in choices)


def test_explicit_missing_format_is_rejected_before_planning(monkeypatch):
    monkeypatch.setattr(flat, "arrange_dimensions", lambda *args: pytest.fail("unavailable format was planned"))
    with pytest.raises(ValueError, match="not found for A0.*A1"):
        flat._choose_paper((0, 0, 200, 100), [], [], "A0", available_formats={"A1": "installed"})


def test_rejects_layout_conflicts_instead_of_returning_bad_candidate(monkeypatch):
    monkeypatch.setattr(flat, "arrange_dimensions", lambda *args: {"conflicts": ["title reservation"]})
    with pytest.raises(ValueError, match="DOES_NOT_FIT.*A3.*title reservation"):
        flat._choose_paper((0, 0, 120, 80), [], [], available_formats={"A3": "installed"})


def test_blocks_fit_if_holes_would_be_unreadably_small(monkeypatch):
    monkeypatch.setattr(flat, "arrange_dimensions", lambda *args: pytest.fail("unreadable scale was planned"))
    with pytest.raises(ValueError, match="minimum readable scale 0.25"):
        flat._choose_paper((0, 0, 1500, 1400), [], [SimpleNamespace(size=(2, 9))],
                           available_formats={"A3": "installed"})


def test_explicit_scale_and_gb_format_are_preserved(monkeypatch):
    monkeypatch.setattr(flat, "arrange_dimensions", lambda *args: {"conflicts": []})
    result = flat._choose_paper((0, 0, 900, 700), [], [], "A2", "1:4",
                               available_formats={"A2": "installed","A1": "installed"})
    assert result[:2] == ("A2", .25)


def test_detects_existing_native_gb_files_across_installation(tmp_path, monkeypatch):
    monkeypatch.setenv("ProgramData", str(tmp_path))
    base = tmp_path/"SOLIDWORKS"/"SOLIDWORKS 2025"/"lang"
    local = base/"Chinese-Simplified"/"sheetformat"
    alternate = base/"Alternate"/"sheetformat"
    local.mkdir(parents=True)
    alternate.mkdir(parents=True)
    (local/"a4 - gb.slddrt").touch()
    (alternate/"a2 - gb.slddrt").touch()
    (alternate/"a0 - iso.slddrt").touch()
    formats = flat._gb_formats(SimpleNamespace(RevisionNumber="33.0.0"),
                               SimpleNamespace(GetTemplateName=str(local/"a4 - gb.slddrt")))
    assert formats == {"A4": local/"a4 - gb.slddrt", "A4P": local/"a4 - gb.slddrt",
                       "A2": alternate/"a2 - gb.slddrt"}
