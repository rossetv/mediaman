"""Tests for the migration report."""

from __future__ import annotations

import pytest

from mediaman.domain.engine.migrate.report import MigrationReport, common_cause


class TestMigrationReport:
    def test_counts_and_lines_are_rendered_in_plain_words(self):
        report = MigrationReport()
        report.adopted("series", 2)
        report.skipped("series")
        report.unresolved("series", "Invented Show has no TMDB id")
        report.numbering_difference("Invented Show: season 2 has 9 episodes here, 10 at TVmaze")

        text = report.render()

        assert "series: 2 adopted, 1 skipped, 1 unresolved" in text
        assert "Invented Show has no TMDB id" in text
        assert "season 2 has 9 episodes here" in text
        assert report.count("series", "adopted") == 2
        assert report.count("movies", "adopted") == 0

    def test_a_long_list_of_unresolved_titles_is_cut_and_counted(self):
        report = MigrationReport()
        for n in range(250):
            report.unresolved("movie", f"Invented Film {n}")

        text = report.render()

        assert "Invented Film 199" in text and "Invented Film 200" not in text
        assert "and 50 more" in text
        assert "movie: 0 adopted, 0 skipped, 250 unresolved" in text

    def test_titles_not_adopted_come_first_and_are_never_pushed_out_by_file_lines(self):
        report = MigrationReport()
        for n in range(300):
            report.unresolved("quality", f"Invented/file {n}.mkv kept as unknown")
        report.unresolved("series", "Invented Show: no TMDB id")
        report.unresolved("movie", "Invented Film (2020): no path")

        text = report.render()

        assert "Invented Show: no TMDB id" in text and "Invented Film (2020): no path" in text
        assert text.index("Invented Film (2020)") < text.index("Invented/file 0.mkv")

    def test_the_full_report_lists_every_line(self):
        report = MigrationReport()
        for n in range(250):
            report.unresolved("movie", f"Invented Film {n}")

        text = report.render(full=True)

        assert "Invented Film 249" in text and "more" not in text

    def test_an_empty_report_says_so(self):
        assert MigrationReport().render() == "Nothing was adopted."


@pytest.mark.parametrize(
    ("reasons", "cause"),
    [
        (["Show 1: no TMDB id, and no TMDB key to find one by TVDB id 5"], "no_tmdb"),
        (["Show 1: no TMDB id; TMDB could not be reached for TVDB id 5"], "tmdb_away"),
        (["Show 1: no TMDB id; TMDB has no series for TVDB id 5", "Film: no TMDB id"], "match"),
        (["Show 1: no TMDB id", "Show 2: no TMDB id; TMDB could not be reached"], None),
    ],
)
def test_tmdb_that_was_not_asked_is_another_cause_than_tmdb_that_knows_no_match(reasons, cause):
    assert common_cause(reasons) == cause
