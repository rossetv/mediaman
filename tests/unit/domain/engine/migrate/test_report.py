"""Tests for the migration report."""

from __future__ import annotations

from mediaman.domain.engine.migrate.report import MigrationReport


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
            report.unresolved("movies", f"Invented Film {n}")

        text = report.render()

        assert "Invented Film 199" in text and "Invented Film 200" not in text
        assert "and 50 more" in text
        assert "movies: 0 adopted, 0 skipped, 250 unresolved" in text

    def test_an_empty_report_says_so(self):
        assert MigrationReport().render() == "Nothing was adopted."
