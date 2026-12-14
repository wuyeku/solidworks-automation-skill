from types import SimpleNamespace

from scripts import sw_drawing_flat_existing as drawing
from scripts.sw_drawing_slot_layout import Ink, _focused_findings, _preview_external_label, _preview_offset


def test_external_text_can_use_space_along_its_lane_without_moving_witnesses():
    ink = Ink(lines=(((20, 5), (20, 12)), ((28, 7), (28, 12)),
                     ((20, 10), (5, 10)), ((20, 10), (28, 10)), ((28, 10), (34, 10))),
              arrows=((16, 9, 20, 11), (28, 9, 32, 11)),
              labels=((5.25, 10.3, 14, 13),), arrow_tips=((20, 10), (28, 10)))
    row = {"axis": 0, "kind": "linear"}
    moved = _preview_external_label(ink, row, -4)
    assert moved.labels == ((1.25, 10.3, 10, 13),)
    assert moved.lines[2] == ((20, 10), (1, 10))
    assert moved.lines[:2] == ink.lines[:2]
    assert moved.arrows == ink.arrows and moved.arrow_tips == ink.arrow_tips
    assert _preview_external_label(ink, row, 6) is None
    assert _preview_external_label(_preview_offset(ink, row, 2), row, -4).arrow_tips == ((20, 12), (28, 12))


def test_focused_review_only_seeds_verified_pairs():
    serious = {"dimension": "a", "other": "b"}
    unrelated = {"dimension": "a", "other": "c"}
    findings = [serious, unrelated, {"dimension": "a", "opening": "p"}]
    assert _focused_findings(findings, [("b", "a")]) == [serious]
    assert _focused_findings(findings, None) == findings


def test_native_title_leaves_missing_drawing_number_link_and_accepts_explicit_value():
    writes = []
    notes = [SimpleNamespace(PropertyLinkedText=f'$PRPSHEET:"{key}"') for key in ("代号", "第X张")]
    manager = SimpleNamespace(Add3=lambda *args: writes.append(args))
    extension = SimpleNamespace(CustomPropertyManager=lambda scope: manager)
    sheet = SimpleNamespace(GetNotes=lambda: notes)
    doc = SimpleNamespace(Extension=extension, GetFirstView=lambda: sheet)
    assert drawing._native_title(doc, {}) == {"第X张": "1"}
    assert notes[0].PropertyLinkedText == '$PRPSHEET:"代号"'
    assert drawing._native_title(doc, {"drawingNumber": "DP-42"}) == {"代号": "DP-42"}
    assert notes[0].PropertyLinkedText == '$PRP:"代号"'
    assert [args[2] for args in writes] == ["1", "DP-42"]
