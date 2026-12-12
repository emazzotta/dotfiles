import subprocess
from pathlib import Path

import pytest

from bin.tests.conftest import requires_tool


def make_video(path):
    subprocess.run(
        ["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc=duration=1:size=64x64:rate=10",
         "-pix_fmt", "yuv420p", str(path)],
        check=True,
    )


def frame_count(path):
    probe = subprocess.run(
        ["ffprobe", "-v", "error", "-count_packets", "-select_streams", "v:0",
         "-show_entries", "stream=nb_read_packets", "-of", "csv=p=0", str(path)],
        capture_output=True, text=True, check=True,
    )
    return int(probe.stdout.strip())


@pytest.fixture
def videomerge_mod(load_script):
    return load_script("videomerge")


@pytest.fixture
def merge(run_cli, tmp_path):
    work = tmp_path / "work"
    work.mkdir()
    make_video(work / "one.mp4")
    make_video(work / "it's two.mp4")
    make_video(work / "Holiday Trip Part 1.mp4")
    make_video(work / "Holiday Trip Part 2.mp4")
    clip_frames = frame_count(work / "one.mp4")

    def _run(*videos):
        return run_cli("videomerge", [str(video) for video in videos], cwd=work)
    _run.work = work
    _run.clip_frames = clip_frames
    return _run


class TestVideomerge:
    @pytest.mark.parametrize(
        "filenames,expected",
        [
            (["Holiday Trip Part 1.mp4", "Holiday Trip Part 2.mp4"], "Holiday Trip merged.mp4"),
            (["Holiday Trip - Part 1.mp4", "Holiday Trip - Part 2.mp4"], "Holiday Trip merged.mp4"),
            (["Holiday Trip (Part 1).mp4", "Holiday Trip (Part 2).mp4"], "Holiday Trip merged.mp4"),
            (["Holiday Trip [Part 1].mp4", "Holiday Trip [Part 2].mp4"], "Holiday Trip merged.mp4"),
            (["Holiday Trip Part 1.mp4", "Holiday Trip part 2.mp4"], "Holiday Trip merged.mp4"),
            (["Holiday Trip - Teil 1.mp4", "Holiday Trip - Teil 2.mp4"], "Holiday Trip merged.mp4"),
            (["Holiday Trip - Parte 1.mp4", "Holiday Trip - Parte 2.mp4"], "Holiday Trip merged.mp4"),
            (["Holiday Trip (1 of 2).mp4", "Holiday Trip (2 of 2).mp4"], "Holiday Trip merged.mp4"),
            (["Holiday Trip 1.mp4", "Holiday Trip 2.mp4", "Holiday Trip 3.mp4"], "Holiday Trip merged.mp4"),
            (["Holiday Trip (1).mp4", "Holiday Trip (2).mp4"], "Holiday Trip merged.mp4"),
            (["Holiday Trip.mp4", "Holiday Trip 2.mp4"], "Holiday Trip merged.mp4"),
            (["Holiday Trip.mp4", "Holiday Trip (Part 2).mp4"], "Holiday Trip merged.mp4"),
            (["Holiday Trip (2026) Part 1.mp4", "Holiday Trip (2026) Part 2.mp4"], "Holiday Trip (2026) merged.mp4"),
            (["Holiday Trip [HD] (1).mp4", "Holiday Trip [HD] (2).mp4"], "Holiday Trip [HD] merged.mp4"),
            (["Holiday Trip - Intro.mp4", "Holiday Trip - Outro.mp4"], "Holiday Trip merged.mp4"),
            (["Movie Part 1 - 1080p.mp4", "Movie Part 2 - 1080p.mp4"], "Movie merged.mp4"),
            (["Movie 1 - 1080p.mp4", "Movie 2 - 1080p.mp4"], "Movie merged.mp4"),
            (["Movie (1) [HD].mp4", "Movie (2) [HD].mp4"], "Movie merged.mp4"),
            (["Holiday_Trip_pt1.mp4", "Holiday_Trip_pt2.mp4"], "Holiday_Trip_merged.mp4"),
            (["holiday-trip-part-1.mp4", "holiday-trip-part-2.mp4"], "holiday-trip-merged.mp4"),
            (["My.Movie.2026.Part.1.mp4", "My.Movie.2026.Part.2.mp4"], "My.Movie.2026.merged.mp4"),
            (["clip1.mp4", "clip2.mp4"], "clip_merged.mp4"),
            (["clip01.mp4", "clip02.mp4"], "clip_merged.mp4"),
            (["clip10.mp4", "clip11.mp4"], "clip_merged.mp4"),
            (["video_p1.mp4", "video_p2.mp4"], "video_merged.mp4"),
            (["Show_S01E01.mp4", "Show_S01E02.mp4"], "Show_S01_merged.mp4"),
            (["IMG_1234.mp4", "IMG_5678.mp4"], "IMG_merged.mp4"),
            (["The Last Part.mp4", "The Last Part 2.mp4"], "The Last Part merged.mp4"),
            (["Part 1 - Holiday Trip.mp4", "Part 2 - Holiday Trip.mp4"], "Holiday Trip merged.mp4"),
            (["01 - Holiday Trip.mp4", "02 - Holiday Trip.mp4"], "Holiday Trip merged.mp4"),
            (["01 - (2026) Holiday Trip.mp4", "02 - (2026) Holiday Trip.mp4"], "(2026) Holiday Trip merged.mp4"),
            (["01_Holiday_Trip.mp4", "02_Holiday_Trip.mp4"], "Holiday_Trip_merged.mp4"),
            (["Tutorial - Setup.mp4", "Tutorial - Usage.mp4"], "Tutorial merged.mp4"),
            (["2026-12-11_morning.mp4", "2026-12-11_evening.mp4"], "2026-12-11_merged.mp4"),
            (["/dir/a/Trip Part 1.mp4", "/dir/b/Trip Part 2.mp4"], "Trip merged.mp4"),
            (["one.mp4", "one.mp4"], "one_merged.mp4"),
        ],
    )
    def test_should_derive_output_name_from_common_title_base(self, videomerge_mod, filenames, expected):
        paths = [Path(name) for name in filenames]

        assert videomerge_mod.determine_output_name(paths) == expected

    @pytest.mark.parametrize(
        "filenames",
        [
            ["one.mp4", "it's two.mp4"],
            ["one.mp4", "other.mp4"],
            ["camera.mp4", "camping.mp4"],
            ["The Matrix.mp4", "The Godfather.mp4"],
            ["The Matrix 1080p.mp4", "The Godfather 1080p.mp4"],
            ["My Cat.mp4", "My Dog.mp4"],
            ["Video of my dog at the park.mp4", "Video about cooking pasta.mp4"],
            ["Part 1.mp4", "Part 2.mp4"],
            ["1.mp4", "2.mp4"],
            ["10.mp4", "11.mp4"],
            ["foo_1080p.mp4", "bar_1080p.mp4"],
            ["2026-01-01.mp4", "2026-05-19.mp4"],
        ],
    )
    def test_should_fall_back_to_merged_mp4_when_titles_share_no_meaningful_base(
        self, videomerge_mod, filenames
    ):
        paths = [Path(name) for name in filenames]

        assert videomerge_mod.determine_output_name(paths) == "merged.mp4"

    @requires_tool("ffmpeg")
    def test_should_merge_videos_given_as_relative_paths(self, merge):
        result = merge("one.mp4", "one.mp4")

        assert result.returncode == 0, result.stderr
        assert frame_count(merge.work / "one_merged.mp4") == 2 * merge.clip_frames

    @requires_tool("ffmpeg")
    def test_should_merge_videos_given_as_absolute_paths(self, merge):
        result = merge(merge.work / "one.mp4", merge.work / "one.mp4")

        assert result.returncode == 0, result.stderr
        assert frame_count(merge.work / "one_merged.mp4") == 2 * merge.clip_frames

    @requires_tool("ffmpeg")
    def test_should_merge_similar_titled_videos_into_common_base_name(self, merge):
        result = merge("Holiday Trip Part 1.mp4", "Holiday Trip Part 2.mp4")

        assert result.returncode == 0, result.stderr
        assert frame_count(merge.work / "Holiday Trip merged.mp4") == 2 * merge.clip_frames

    @requires_tool("ffmpeg")
    def test_should_merge_a_video_whose_name_holds_a_single_quote(self, merge):
        result = merge("one.mp4", "it's two.mp4")

        assert result.returncode == 0, result.stderr
        assert frame_count(merge.work / "merged.mp4") == 2 * merge.clip_frames

    @requires_tool("ffmpeg")
    def test_should_fail_when_a_video_is_missing(self, merge):
        result = merge("one.mp4", "missing.mp4")

        assert result.returncode == 1
        assert "not found" in result.stderr

    @requires_tool("ffmpeg")
    def test_should_refuse_to_overwrite_an_input_file(self, merge):
        make_video(merge.work / "merged.mp4")

        result = merge("merged.mp4", "it's two.mp4")

        assert result.returncode == 1
        assert "matches an input file" in result.stderr

    def test_should_print_help_and_exit_zero(self, run_cli):
        result = run_cli("videomerge", ["--help"])

        assert result.returncode == 0
        assert "videos" in result.stdout
