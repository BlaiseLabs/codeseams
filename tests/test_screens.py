"""Test that reading is counted in screens, the same for one huge file and for many small ones."""

from __future__ import annotations

from codeseams.scoring.score import lines_read, measures
from codeseams.scoring.score_sources import SourceFile
from codeseams.scoring.screens import line_of


def _file(path: str, lines: int, text: str = "", places: tuple = ()) -> SourceFile:
    return SourceFile(path, lines, "", (), text, (), places)


def _read(ranked: list[str], files: list[SourceFile], definition: str = "find") -> tuple[int, int]:
    result = lines_read({"answer_file": "big.ts", "definition": definition}, ranked, files)
    return result["screens_quick"], result["screens_careful"]


def test_a_huge_file_costs_the_scrolling_to_the_answer() -> None:
    assert _read(["big.ts"], [_file("big.ts", 3000, places=(("find", 2510),))]) == (51, 51)


def test_a_small_wrong_file_costs_one_screen() -> None:
    files = [_file("big.ts", 300, places=(("find", 20),)), _file("wrong.ts", 40)]
    assert _read(["wrong.ts", "big.ts"], files) == (2, 2)


def test_a_big_wrong_file_costs_a_careful_reader_all_of_it() -> None:
    files = [_file("big.ts", 300, places=(("find", 20),)), _file("wrong.ts", 1000)]
    assert _read(["wrong.ts", "big.ts"], files) == (2, 21)


def test_a_miss_costs_the_whole_project_and_is_never_answered_soon() -> None:
    files = [_file("big.ts", 100, places=(("find", 20),)), _file("wrong.ts", 100)]
    result = lines_read({"answer_file": "big.ts", "definition": "find"}, ["wrong.ts"], files)
    assert (result["screens_quick"], result["screens_careful"]) == (4, 4)
    assert measures([result])["found_soon_quick"] == 0


def test_a_method_is_found_after_a_split_moved_it_to_a_helper_class() -> None:
    text = "class StoreSearch:\n    x = 1\n\n    def find(self):\n        pass\n"
    assert line_of(_file("search.py", 5, text), "Store.find") == 4


def test_guesses_saved_before_screens_were_counted_still_score() -> None:
    assert "median_screens_quick" not in measures([{"lines_read": 3, "first_file_right": True, "missed": False}])
