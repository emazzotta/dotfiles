import asyncio
import base64
import io
import json
import os
import re
import struct
import threading
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from types import SimpleNamespace

import pytest

SCRIPT = "snl-sync"
ANSI_CODE = re.compile(r"\x1b\[[0-9;]*m")
BOT_USERNAME_LITERAL = re.compile(r'"[A-Za-z0-9]+[Bb]ot"')
ENVIFY_REFUSES = "printf 'keyguard cancelled\\n' >&2\nreturn 1\n"
FLAC_MAGIC = b"fLaC"
LAST_STREAMINFO_BLOCK = bytes([0x80])
STEREO_44K_16BIT = (44100 << 44) | (1 << 41) | (15 << 36)


class FakeTags(dict):
    def __init__(self):
        super().__init__()
        self.saved = None

    def save(self):
        self.saved = dict(self)


class FakeMusicTag:
    def __init__(self):
        self.files = {}

    def load_file(self, file):
        return self.files.setdefault(Path(file).name, FakeTags())


@pytest.fixture
def snl(load_script):
    module = load_script(SCRIPT)
    module.music_tag = FakeMusicTag()
    return module


@pytest.fixture
def snl_with_music_tag(snl, monkeypatch):
    monkeypatch.setattr(snl, "music_tag", pytest.importorskip("music_tag"))
    return snl


def read_flac(path):
    return pytest.importorskip("mutagen.flac").FLAC(path)


def write_flac(path, artists, title):
    info = struct.pack(">HH3s3sQ16s", 4096, 4096, bytes(3), bytes(3), STEREO_44K_16BIT, bytes(16))
    path.write_bytes(FLAC_MAGIC + LAST_STREAMINFO_BLOCK + len(info).to_bytes(3, "big") + info)
    tags = read_flac(path)
    tags["artist"] = list(artists)
    tags["title"] = title
    tags.save()


def refuse_network(*args, **kwargs):
    raise OSError("network is off in tests")


def make_track(snl, track_id="abc", name="Song", artists=("A", "B")):
    return snl.Track(id=track_id, name=name, artists=tuple(artists))


class TestTrack:
    def should_build_a_track_from_a_playlist_item(self, snl):
        item = {"track": {"id": "abc", "name": "Song", "is_local": False,
                          "artists": [{"name": "A"}, {"name": "B"}]}}

        track = snl.Track.from_playlist_item(item)

        assert track == make_track(snl)

    @pytest.mark.parametrize("item", [
        {"track": None},
        {"track": {"id": None, "name": "Local", "is_local": True, "artists": []}},
    ])
    def should_skip_local_and_missing_tracks(self, snl, item):
        assert snl.Track.from_playlist_item(item) is None

    def should_render_the_spotify_url_and_label(self, snl):
        track = make_track(snl)

        assert track.url == "https://open.spotify.com/track/abc"
        assert track.uri == "spotify:track:abc"
        assert track.artist == "A, B"
        assert track.label == "A, B - Song"


class TestRestoreTags:
    def should_replace_every_artist_and_the_title_with_the_spotify_values(
            self, snl_with_music_tag, tmp_path):
        file = tmp_path / "Mark Burger - Wunder.flac"
        write_flac(file, artists=["Mark Burger"], title="Wunder")
        track = make_track(snl_with_music_tag, name="Wünder - Extended Mix",
                           artists=("Mark Bürger", "Änni"))

        snl_with_music_tag.restore_tags(file, track)

        tags = read_flac(file)
        assert tags["artist"] == ["Mark Bürger, Änni"]
        assert tags["title"] == ["Wünder - Extended Mix"]

    def should_collapse_several_artist_values_into_the_spotify_artists(
            self, snl_with_music_tag, tmp_path):
        file = tmp_path / "song.flac"
        write_flac(file, artists=["Mark Burger", "Anni"], title="Song")

        snl_with_music_tag.restore_tags(file, make_track(snl_with_music_tag))

        assert read_flac(file)["artist"] == ["A, B"]


class TestFindPlaylist:
    PLAYLISTS = [{"id": "p0", "name": "00 Listen Later"}, {"id": "p1", "name": "01 Sort'n'Load"}]

    @pytest.mark.parametrize("wanted", ["01 Sort'n'Load", "01_Sort'n'Load", "01 sort'n'load"])
    def should_match_names_ignoring_case_and_underscores(self, snl, wanted):
        playlist = snl.find_playlist(self.PLAYLISTS, wanted)

        assert playlist == snl.Playlist(id="p1", name="01 Sort'n'Load")

    def should_fail_when_no_playlist_matches(self, snl):
        with pytest.raises(snl.SyncError, match="not found"):
            snl.find_playlist(self.PLAYLISTS, "nope")


class TestSyncState:
    def should_start_empty_when_the_state_file_is_missing(self, snl, tmp_path):
        state = snl.SyncState.load(tmp_path / "done.json")

        assert not state.is_done("abc")

    def should_persist_done_tracks_across_loads(self, snl, tmp_path):
        path = tmp_path / "nested" / "done.json"
        state = snl.SyncState.load(path)

        state.mark_done(make_track(snl), Path("/x/A - Song.mp3"))
        state.save()

        assert snl.SyncState.load(path).is_done("abc")
        assert json.loads(path.read_text())["abc"]["file"] == "/x/A - Song.mp3"


class TestSelectNewTracks:
    def should_keep_playlist_order_and_skip_done_tracks(self, snl, tmp_path):
        state = snl.SyncState.load(tmp_path / "done.json")
        done = make_track(snl, "old", "Old")
        state.mark_done(done, Path("/x/old.mp3"))
        tracks = [make_track(snl, "n1", "New 1"), done, make_track(snl, "n2", "New 2")]

        assert snl.select_new_tracks(tracks, state) == [tracks[0], tracks[2]]


class TestSelectDoneTracks:
    def should_keep_each_done_track_once_in_playlist_order(self, snl, tmp_path):
        state = snl.SyncState.load(tmp_path / "done.json")
        first, second = make_track(snl, "d1", "Done 1"), make_track(snl, "d2", "Done 2")
        for track in (first, second):
            state.mark_done(track, Path(f"/x/{track.id}.mp3"))
        tracks = [first, make_track(snl, "new", "New"), second, first]

        assert snl.select_done_tracks(tracks, state) == [first, second]


class FakeFile:
    def __init__(self, name, mime_type):
        self.name = name
        self.mime_type = mime_type


class FakeMessage:
    def __init__(self, text="", audio=False, document=False, file=None, buttons=None):
        self.raw_text = text
        self.audio = object() if audio else None
        self.document = object() if document else None
        self.file = file
        self.buttons = buttons
        self.clicked = None

    async def click(self, *, text):
        self.clicked = text

    async def download_media(self, file):
        target = Path(file) / self.file.name
        target.write_bytes(b"audio")
        return str(target)


def audio_reply(name="A - Song.mp3"):
    return FakeMessage(audio=True, file=FakeFile(name, "audio/mpeg"))


def buttons_reply(rows):
    buttons = [[SimpleNamespace(text=label) for label in row] for row in rows]
    return FakeMessage(text="Choose format", buttons=buttons)


class FakeConversation:
    def __init__(self, replies):
        self.replies = list(replies)
        self.sent = []

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    async def send_message(self, text):
        self.sent.append(text)

    async def get_response(self):
        if not self.replies:
            raise asyncio.TimeoutError()
        return self.replies.pop(0)


def fetch(snl, replies, tmp_path, quality="flac", **kwargs):
    conv = FakeConversation(replies)
    track = make_track(snl)
    preferences = snl.QUALITY_PREFERENCES[quality]
    return conv, asyncio.run(snl.fetch_track(conv, track, tmp_path, preferences, **kwargs))


class TestFetchTrack:
    def should_send_the_track_link_and_download_the_audio_reply(self, snl, tmp_path):
        conv, saved = fetch(snl, [audio_reply()], tmp_path)

        assert conv.sent == ["https://open.spotify.com/track/abc"]
        assert saved == tmp_path / "A - Song.mp3"
        assert saved.read_bytes() == b"audio"

    def should_treat_an_audio_document_as_audio(self, snl, tmp_path):
        reply = FakeMessage(document=True, file=FakeFile("A - Song.flac", "audio/flac"))

        _, saved = fetch(snl, [reply], tmp_path)

        assert saved == tmp_path / "A - Song.flac"

    def should_click_the_preferred_quality_button_before_downloading(self, snl, tmp_path):
        choice = buttons_reply([["MP3 128", "MP3 320"], ["FLAC"]])

        fetch(snl, [choice, audio_reply()], tmp_path, quality="flac")

        assert choice.clicked == "FLAC"

    def should_fall_back_to_the_next_quality_when_the_preferred_is_missing(self, snl, tmp_path):
        choice = buttons_reply([["MP3 128", "MP3 320"]])

        fetch(snl, [choice, audio_reply()], tmp_path, quality="flac")

        assert choice.clicked == "MP3 320"

    def should_fail_naming_the_buttons_when_none_matches_a_quality(self, snl, tmp_path):
        choice = buttons_reply([["Track A", "Track B"]])

        with pytest.raises(snl.FetchError, match="Track A, Track B"):
            fetch(snl, [choice, audio_reply()], tmp_path)

        assert choice.clicked is None

    def should_wait_through_progress_texts_until_the_audio_arrives(self, snl, tmp_path):
        replies = [FakeMessage(text="Searching..."), FakeMessage(text="Downloading"), audio_reply()]

        _, saved = fetch(snl, replies, tmp_path)

        assert saved.name == "A - Song.mp3"

    def should_fail_with_the_last_bot_text_when_no_audio_arrives_in_time(self, snl, tmp_path):
        with pytest.raises(snl.FetchError, match="Not found"):
            fetch(snl, [FakeMessage(text="Not found")], tmp_path)

    def should_fail_with_a_timeout_message_when_the_bot_stays_silent(self, snl, tmp_path):
        with pytest.raises(snl.FetchError, match="no reply"):
            fetch(snl, [], tmp_path)

    def should_give_up_after_too_many_replies(self, snl, tmp_path):
        replies = [FakeMessage(text=f"step {i}") for i in range(3)] + [audio_reply()]

        with pytest.raises(snl.FetchError, match="3 replies"):
            fetch(snl, replies, tmp_path, max_replies=3)

    def should_send_artist_and_title_when_querying_by_text(self, snl, tmp_path):
        conv, _ = fetch(snl, [audio_reply()], tmp_path, query=snl.QueryMode.TEXT)

        assert conv.sent == ["A, B - Song"]


class TestRunSync:
    def run(self, snl, tmp_path, scripts):
        state = snl.SyncState.load(tmp_path / "state" / "done.json")
        tracks = [make_track(snl, f"t{i}", f"Song {i}") for i in range(len(scripts))]
        conversations = [FakeConversation(replies) for replies in scripts]
        opened = iter(conversations)
        report = asyncio.run(snl.run_sync(
            tracks, lambda: next(opened), tmp_path / "inbox", state,
            snl.QUALITY_PREFERENCES["flac"], delay=0,
        ))
        return report, state, conversations

    def should_download_every_track_and_record_each_success_immediately(self, snl, tmp_path):
        scripts = [[audio_reply("t0.mp3")], [audio_reply("t1.mp3")]]

        report, state, _ = self.run(snl, tmp_path, scripts)

        assert [saved.name for _, saved in report.downloaded] == ["t0.mp3", "t1.mp3"]
        assert report.failed == []
        assert snl.SyncState.load(state.path).is_done("t1")

    def should_keep_going_after_a_failure_and_report_it(self, snl, tmp_path):
        scripts = [[FakeMessage(text="Not found")], [audio_reply("t1.mp3")]]

        report, state, _ = self.run(snl, tmp_path, scripts)

        assert [track.id for track, _ in report.downloaded] == ["t1"]
        assert report.failed == [(snl.Track("t0", "Song 0", ("A", "B")), "bot said 'Not found'")]
        assert not snl.SyncState.load(state.path).is_done("t0")

    def should_open_one_conversation_per_track(self, snl, tmp_path):
        scripts = [[audio_reply("t0.mp3")], [audio_reply("t1.mp3")]]

        _, _, conversations = self.run(snl, tmp_path, scripts)

        assert [conv.sent for conv in conversations] == [["https://open.spotify.com/track/t0"],
                                                         ["https://open.spotify.com/track/t1"]]

    def should_write_the_spotify_artists_and_title_into_each_download(self, snl, tmp_path):
        self.run(snl, tmp_path, [[audio_reply("t0.mp3")], [audio_reply("t1.mp3")]])

        assert {name: tags.saved for name, tags in snl.music_tag.files.items()} == {
            "t0.mp3": {"artist": "A, B", "tracktitle": "Song 0"},
            "t1.mp3": {"artist": "A, B", "tracktitle": "Song 1"},
        }

    def should_keep_a_download_whose_tags_cannot_be_written_and_warn(
            self, snl_with_music_tag, tmp_path, capsys):
        report, state, _ = self.run(snl_with_music_tag, tmp_path, [[audio_reply("t0.mp3")]])

        assert [saved.name for _, saved in report.downloaded] == ["t0.mp3"]
        assert snl_with_music_tag.SyncState.load(state.path).is_done("t0")
        assert "A, B - Song 0: kept the bot's tags" in capsys.readouterr().out

    def should_create_the_destination_directory(self, snl, tmp_path):
        self.run(snl, tmp_path, [[audio_reply("t0.mp3")]])

        assert (tmp_path / "inbox" / "t0.mp3").exists()

    def should_announce_each_track_then_its_outcome(self, snl, tmp_path, capsys):
        scripts = [[FakeMessage(text="Not found")], [audio_reply("t1.mp3")]]

        self.run(snl, tmp_path, scripts)

        log = snl.logger
        bullets = {"info": log.BOLD + log.BLUE, "warn": log.BOLD + log.YELLOW, "success": log.BOLD + log.GREEN}
        lines = capsys.readouterr().out.splitlines()
        announced = [
            (next((kind for kind, color in bullets.items() if line.startswith(color + "●")), None),
             ANSI_CODE.sub("", line).removeprefix("● ").split(":")[0])
            for line in lines
        ]
        assert announced == [
            ("info", "fetching A, B - Song 0"), ("warn", "A, B - Song 0"),
            ("info", "fetching A, B - Song 1"), ("success", "A, B - Song 1 -> t1.mp3"),
        ]


class FakeHttp:
    def __init__(self, responses):
        self.responses = responses
        self.calls = []

    def __call__(self, url, headers, data=None, method=None):
        self.calls.append((url, headers, data, method))
        return self.responses[url]


def playlist_item(track_id, name="Song"):
    return {"track": {"id": track_id, "name": name, "is_local": False, "artists": [{"name": "A"}]}}


class TestSpotify:
    def should_mint_a_user_token_with_basic_auth_and_the_refresh_grant(self, snl):
        http = FakeHttp({snl.SPOTIFY_TOKEN_URL: {"access_token": "tok"}})

        token = snl.mint_user_token("id", "secret", "refresh", http=http)

        _, headers, data, _ = http.calls[0]
        assert token == "tok"
        assert headers["Authorization"] == "Basic " + base64.b64encode(b"id:secret").decode()
        assert data == b"grant_type=refresh_token&refresh_token=refresh"

    def should_persist_a_rotated_refresh_token_when_spotify_returns_a_new_one(self, snl):
        http = FakeHttp({snl.SPOTIFY_TOKEN_URL: {"access_token": "tok", "refresh_token": "new-ref"}})
        stored = []

        token = snl.mint_user_token("id", "secret", "old-ref", http=http, on_refresh_token=stored.append)

        assert token == "tok"
        assert stored == ["new-ref"]

    def should_not_persist_when_spotify_returns_the_same_refresh_token(self, snl):
        http = FakeHttp({snl.SPOTIFY_TOKEN_URL: {"access_token": "tok", "refresh_token": "same"}})
        stored = []

        snl.mint_user_token("id", "secret", "same", http=http, on_refresh_token=stored.append)

        assert stored == []

    def should_point_at_spotify_login_when_the_refresh_token_is_revoked(self, snl):
        body = io.BytesIO(b'{"error":"invalid_grant","error_description":"Refresh token revoked"}')

        def refuse(url, headers, data=None, method=None):
            raise urllib.error.HTTPError(url, 400, "Bad Request", {}, body)

        with pytest.raises(snl.SyncError, match="Refresh token revoked.*snl-sync --spotify-login"):
            snl.mint_user_token("id", "secret", "revoked", http=refuse)

    def should_not_suggest_spotify_login_when_client_credentials_are_invalid(self, snl):
        body = io.BytesIO(b'{"error":"invalid_client","error_description":"Invalid client"}')

        def refuse(url, headers, data=None, method=None):
            raise urllib.error.HTTPError(url, 400, "Bad Request", {}, body)

        with pytest.raises(snl.SyncError, match="HTTP 400 \\(Invalid client\\)") as exc_info:
            snl.mint_user_token("bad", "bad", "tok", http=refuse)
        assert "--spotify-login" not in str(exc_info.value)

    def should_fail_cleanly_on_non_json_spotify_token_errors(self, snl):
        def refuse(url, headers, data=None, method=None):
            raise urllib.error.HTTPError(url, 503, "Service Unavailable", {}, None)

        with pytest.raises(snl.SyncError, match="HTTP 503"):
            snl.mint_user_token("id", "secret", "tok", http=refuse)

    def should_build_the_spotify_authorize_url_with_playlist_scopes(self, snl):
        url = snl.build_spotify_authorize_url("cid", "http://127.0.0.1:15298/callback.php", "st123")

        parsed = urllib.parse.urlparse(url)
        query = urllib.parse.parse_qs(parsed.query)
        assert f"{parsed.scheme}://{parsed.netloc}{parsed.path}" == snl.SPOTIFY_AUTHORIZE_URL
        assert query["client_id"] == ["cid"]
        assert query["response_type"] == ["code"]
        assert query["redirect_uri"] == ["http://127.0.0.1:15298/callback.php"]
        assert query["state"] == ["st123"]
        assert set(query["scope"][0].split()) == {
            "playlist-read-private", "playlist-modify-private", "playlist-modify-public",
        }

    def should_exchange_an_auth_code_for_a_refresh_token(self, snl):
        http = FakeHttp({snl.SPOTIFY_TOKEN_URL: {"access_token": "acc", "refresh_token": "ref"}})

        refresh = snl.exchange_auth_code("cid", "sec", "http://127.0.0.1:15298/callback.php", "c1", http=http)

        _, headers, data, _ = http.calls[0]
        assert refresh == "ref"
        assert headers["Authorization"] == "Basic " + base64.b64encode(b"cid:sec").decode()
        assert urllib.parse.parse_qs(data.decode()) == {
            "grant_type": ["authorization_code"],
            "code": ["c1"],
            "redirect_uri": ["http://127.0.0.1:15298/callback.php"],
        }

    def should_capture_the_oauth_callback_ignoring_unrelated_paths(self, snl):
        with snl.OAuthCallbackServer(("127.0.0.1", 0), "/callback.php") as server:
            port = server.server_address[1]

            def send_requests():
                try:
                    urllib.request.urlopen(f"http://127.0.0.1:{port}/favicon.ico", timeout=2)
                except urllib.error.HTTPError:
                    pass
                with urllib.request.urlopen(
                    f"http://127.0.0.1:{port}/callback.php?code=auth-code&state=st1", timeout=2
                ) as response:
                    assert response.status == 200

            worker = threading.Thread(target=send_requests, daemon=True)
            worker.start()
            code = snl.wait_for_oauth_callback(server, "st1", timeout=5.0)
            worker.join(timeout=2)

        assert code == "auth-code"

    def should_reject_an_oauth_callback_with_a_mismatched_state(self, snl):
        with snl.OAuthCallbackServer(("127.0.0.1", 0), "/callback.php") as server:
            port = server.server_address[1]
            worker = threading.Thread(
                target=lambda: urllib.request.urlopen(
                    f"http://127.0.0.1:{port}/callback.php?code=auth-code&state=wrong", timeout=2
                ).read(),
                daemon=True,
            )
            worker.start()
            with pytest.raises(snl.SyncError, match="state mismatch"):
                snl.wait_for_oauth_callback(server, "expected", timeout=5.0)
            worker.join(timeout=2)

    def should_reject_a_non_loopback_spotify_redirect_uri(self, snl):
        with pytest.raises(snl.SyncError, match="SPOTIPY_REDIRECT_URI"):
            snl.parse_loopback_redirect("https://example.com/callback")

    def should_page_through_all_tracks_skipping_unusable_items(self, snl):
        first = snl.SPOTIFY_TRACKS_URL.format(id="p1")
        http = FakeHttp({
            first: {"items": [playlist_item("t1"), {"track": None}], "next": "https://next"},
            "https://next": {"items": [playlist_item("t2")], "next": None},
        })

        playlist = snl.Playlist(id="p1", name="x")

        tracks = snl.SpotifyClient("tok", http=http).fetch_tracks(playlist)

        assert [track.id for track in tracks] == ["t1", "t2"]
        assert http.calls[0][1] == {"Authorization": "Bearer tok"}

    def should_find_the_playlist_on_a_later_page(self, snl):
        http = FakeHttp({
            snl.SPOTIFY_PLAYLISTS_URL: {"items": [{"id": "p0", "name": "00 Listen Later"}],
                                        "next": "https://next"},
            "https://next": {"items": [{"id": "p1", "name": "01 Sort'n'Load"}], "next": None},
        })

        playlist = snl.SpotifyClient("tok", http=http).find_playlist("01_sort'n'load")

        assert playlist == snl.Playlist(id="p1", name="01 Sort'n'Load")

    def should_remove_tracks_by_uri_in_batches_of_one_hundred(self, snl):
        url = snl.SPOTIFY_ITEMS_URL.format(id="p1")
        http = FakeHttp({url: {"snapshot_id": "s"}})
        tracks = [make_track(snl, f"t{i}") for i in range(101)]

        snl.SpotifyClient("tok", http=http).remove_tracks(snl.Playlist(id="p1", name="x"), tracks)

        bodies = [json.loads(data)["items"] for _, _, data, _ in http.calls]
        assert [len(items) for items in bodies] == [100, 1]
        assert bodies[1] == [{"uri": "spotify:track:t100"}]
        assert {(called, method) for called, _, _, method in http.calls} == {(url, "DELETE")}
        assert http.calls[0][1] == {"Authorization": "Bearer tok",
                                    "Content-Type": "application/json"}

    def should_fail_clearly_when_spotify_refuses_the_removal(self, snl):
        def refuse(url, headers, data=None, method=None):
            raise urllib.error.HTTPError(url, 403, "Forbidden", {}, None)

        client = snl.SpotifyClient("tok", http=refuse)

        with pytest.raises(snl.SyncError, match="removing tracks from 'x' failed: HTTP 403"):
            client.remove_tracks(snl.Playlist(id="p1", name="x"), [make_track(snl)])


class FakeSpotify:
    tracks = []
    removed = []

    def __init__(self, token, http=None):
        self.token = token

    def find_playlist(self, name):
        return SimpleNamespace(id="p1", name=name)

    def fetch_tracks(self, playlist):
        return list(self.tracks)

    def remove_tracks(self, playlist, tracks):
        self.removed.append((playlist.name, [track.id for track in tracks]))


class FakeTelegramClient:
    scripts = []
    started = []
    authorized = True

    def __init__(self, session, api_id, api_hash):
        self.session = SimpleNamespace(save=lambda: "SESSION-STRING")
        self.api = (api_id, api_hash)
        self._scripts = iter(self.scripts)
        self.entities = []

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    async def start(self):
        self.started.append(self.api)

    async def connect(self):
        pass

    async def is_user_authorized(self):
        return self.authorized

    async def disconnect(self):
        pass

    async def get_input_entity(self, name):
        if name == "nobody":
            raise ValueError(f'No user has "{name}" as username')
        return f"entity:{name}"

    def conversation(self, entity, timeout):
        self.entities.append(entity)
        return FakeConversation(next(self._scripts))


@pytest.fixture
def cli(snl, tmp_path, monkeypatch):
    loaded = []
    monkeypatch.setattr(snl, "load_env_via_shell", lambda keys: loaded.append(keys))
    monkeypatch.setattr(snl, "mint_user_token", lambda *args, **kwargs: "tok")
    monkeypatch.setattr(snl, "SpotifyClient", FakeSpotify)
    monkeypatch.setattr(snl, "TelegramClient", FakeTelegramClient)
    monkeypatch.setattr(snl, "StringSession", lambda value=None: value)
    for var in snl.SPOTIFY_VARS + snl.TELEGRAM_VARS:
        monkeypatch.setenv(var, "x")
    monkeypatch.setenv("TELEGRAM_API_ID", "123")
    monkeypatch.setenv("TELEGRAM_MUSIC_BOT", "musicbot")
    monkeypatch.setattr(FakeSpotify, "tracks",
                        [make_track(snl, "t0", "Song 0"), make_track(snl, "t1", "Song 1")])
    monkeypatch.setattr(FakeSpotify, "removed", [])
    monkeypatch.setattr(FakeTelegramClient, "scripts", [])
    monkeypatch.setattr(FakeTelegramClient, "started", [])
    monkeypatch.setattr(FakeTelegramClient, "authorized", True)
    monkeypatch.setattr(snl, "is_interactive", lambda: False)
    monkeypatch.setattr(snl, "can_prompt", lambda: False)
    questions = []
    state = tmp_path / "state.json"
    dest = tmp_path / "inbox"

    def _answer(yes):
        monkeypatch.setattr(snl, "can_prompt", lambda: True)
        monkeypatch.setattr(snl, "confirm", lambda question: questions.append(question) or yes)

    def _run(*args):
        return snl.main(["--state", str(state), "--dest", str(dest), *args])

    return SimpleNamespace(run=_run, answer=_answer, questions=questions,
                           state=state, dest=dest, loaded=loaded, snl=snl)


class TestCli:
    def should_show_usage_for_help(self, run_cli):
        result = run_cli(SCRIPT, ["--help"])

        assert result.returncode == 0
        assert "Sort'n'Load" in result.stdout

    @pytest.mark.parametrize("env,expected", [
        ({"HOME": "/home/me"}, Path("/home/me/Desktop")),
        ({"HOME": "/home/me", "DESKDIR": "/desk"}, Path("/desk")),
    ])
    def should_download_to_the_desktop_by_default(self, load_script, monkeypatch, env, expected):
        monkeypatch.delenv("DESKDIR", raising=False)
        for name, value in env.items():
            monkeypatch.setenv(name, value)

        snl = load_script(SCRIPT)

        assert snl.build_parser().parse_args([]).dest == expected

    def should_list_pending_tracks_without_telegram_in_dry_run(self, cli, capsys):
        cli.snl.TelegramClient = None

        code = cli.run("--dry-run")

        out = capsys.readouterr().out
        assert code == 0
        assert "A, B - Song 0" in out and "A, B - Song 1" in out
        assert cli.loaded == [cli.snl.SPOTIFY_VARS]
        assert not cli.state.exists()

    def should_fail_clearly_when_telethon_is_missing(self, cli, capsys):
        cli.snl.TelegramClient = None

        code = cli.run()

        assert code == 1
        assert "telethon" in capsys.readouterr().err

    def should_fail_clearly_before_downloading_when_music_tag_is_missing(self, cli, capsys):
        cli.snl.music_tag = None

        code = cli.run()

        assert code == 1
        assert "'music_tag' missing" in capsys.readouterr().err
        assert not cli.dest.exists()

    def should_download_pending_tracks_and_exit_zero(self, cli):
        FakeTelegramClient.scripts.extend([[audio_reply("t0.mp3")], [audio_reply("t1.mp3")]])

        code = cli.run("--delay", "0")

        assert code == 0
        assert sorted(p.name for p in cli.dest.iterdir()) == ["t0.mp3", "t1.mp3"]
        assert set(json.loads(cli.state.read_text())) == {"t0", "t1"}
        assert cli.loaded == [cli.snl.SPOTIFY_VARS + cli.snl.TELEGRAM_VARS]

    def should_exit_one_when_a_track_failed(self, cli, capsys):
        FakeTelegramClient.scripts.extend([[FakeMessage(text="Not found")],
                                           [audio_reply("t1.mp3")]])

        code = cli.run("--delay", "0")

        assert code == 1
        assert "Not found" in capsys.readouterr().out

    def should_stop_after_the_limit(self, cli):
        FakeTelegramClient.scripts.extend([[audio_reply("t0.mp3")]])

        code = cli.run("--limit", "1", "--delay", "0")

        assert code == 0
        assert [p.name for p in cli.dest.iterdir()] == ["t0.mp3"]

    def should_fetch_only_the_last_n_tracks_of_the_playlist(self, cli):
        FakeTelegramClient.scripts.extend([[audio_reply("t1.mp3")]])

        code = cli.run("--last", "1", "--delay", "0")

        assert code == 0
        assert set(json.loads(cli.state.read_text())) == {"t1"}

    def should_not_reach_back_past_the_last_n_when_those_are_fetched_already(self, cli, capsys):
        state = cli.snl.SyncState.load(cli.state)
        state.mark_done(make_track(cli.snl, "t1", "Song 1"), Path("/x/t1.mp3"))
        state.save()

        code = cli.run("--last", "1", "--dry-run")

        assert code == 0
        assert "2 tracks, 0 to fetch" in capsys.readouterr().out

    def should_fetch_a_downloaded_track_again_with_refetch(self, cli):
        state = cli.snl.SyncState.load(cli.state)
        state.mark_done(make_track(cli.snl, "t1", "Song 1"), Path("/x/t1.mp3"))
        state.save()
        FakeTelegramClient.scripts.extend([[audio_reply("t1.mp3")]])

        code = cli.run("--last", "1", "--refetch", "--delay", "0")

        assert code == 0
        assert [p.name for p in cli.dest.iterdir()] == ["t1.mp3"]
        assert json.loads(cli.state.read_text())["t1"]["file"] == str(cli.dest / "t1.mp3")
        assert cli.snl.music_tag.files["t1.mp3"].saved == {"artist": "A, B", "tracktitle": "Song 1"}

    def should_reject_a_last_count_below_one(self, run_cli):
        result = run_cli(SCRIPT, ["--last", "0"])

        assert result.returncode == 2
        assert "--last: 0 is not a positive number" in result.stderr

    def should_talk_to_the_bot_named_in_keyguard(self, cli, monkeypatch):
        clients = []
        monkeypatch.setattr(cli.snl, "TelegramClient",
                            lambda *args: clients.append(FakeTelegramClient(*args)) or clients[-1])
        FakeTelegramClient.scripts.extend([[audio_reply("t0.mp3")], [audio_reply("t1.mp3")]])

        cli.run("--delay", "0")

        assert clients[0].entities == ["entity:musicbot", "entity:musicbot"]

    def should_fail_clearly_when_the_bot_username_does_not_exist(self, cli, monkeypatch, capsys):
        monkeypatch.setenv("TELEGRAM_MUSIC_BOT", "nobody")

        code = cli.run()

        assert code == 1
        assert "TELEGRAM_MUSIC_BOT='nobody'" in capsys.readouterr().err

    def should_hardcode_no_telegram_bot_username(self):
        source = (Path(__file__).parent.parent / SCRIPT).read_text()

        assert BOT_USERNAME_LITERAL.search(source) is None

    def should_remove_the_downloaded_tracks_from_the_playlist_when_confirmed(self, cli):
        cli.answer(yes=True)
        FakeTelegramClient.scripts.extend([[FakeMessage(text="Not found")],
                                           [audio_reply("t1.mp3")]])

        cli.run("--delay", "0")

        assert cli.questions == ["Remove 1 downloaded track from 01 Sort'n'Load?"]
        assert FakeSpotify.removed == [("01 Sort'n'Load", ["t1"])]

    def should_keep_the_tracks_in_the_playlist_when_declined(self, cli):
        cli.answer(yes=False)
        FakeTelegramClient.scripts.extend([[audio_reply("t0.mp3")], [audio_reply("t1.mp3")]])

        code = cli.run("--delay", "0")

        assert code == 0
        assert cli.questions == ["Remove 2 downloaded tracks from 01 Sort'n'Load?"]
        assert FakeSpotify.removed == []

    def should_offer_removal_of_tracks_downloaded_in_an_earlier_run(self, cli):
        cli.answer(yes=True)
        state = cli.snl.SyncState.load(cli.state)
        for track in FakeSpotify.tracks:
            state.mark_done(track, Path(f"/x/{track.id}.mp3"))
        state.save()

        code = cli.run()

        assert code == 0
        assert FakeSpotify.removed == [("01 Sort'n'Load", ["t0", "t1"])]

    def should_not_ask_without_a_terminal_to_ask_on(self, cli, monkeypatch):
        monkeypatch.setattr(cli.snl, "confirm", lambda question: pytest.fail("must not prompt"))
        FakeTelegramClient.scripts.extend([[audio_reply("t0.mp3")], [audio_reply("t1.mp3")]])

        code = cli.run("--delay", "0")

        assert code == 0
        assert FakeSpotify.removed == []

    def should_not_ask_in_a_dry_run(self, cli):
        cli.answer(yes=True)
        state = cli.snl.SyncState.load(cli.state)
        state.mark_done(FakeSpotify.tracks[0], Path("/x/t0.mp3"))
        state.save()

        cli.run("--dry-run")

        assert cli.questions == []
        assert FakeSpotify.removed == []

    @pytest.mark.parametrize("returncode,expected", [(0, True), (1, False), (130, False)])
    def should_read_the_answer_from_the_gum_exit_code(self, snl, monkeypatch, returncode, expected):
        commands = []
        monkeypatch.setattr(snl.subprocess, "run",
                            lambda command, check: commands.append(command)
                            or SimpleNamespace(returncode=returncode))

        assert snl.confirm("Remove?") is expected
        assert commands == [["gum", "confirm", "Remove?"]]

    def should_store_the_session_after_login(self, cli, monkeypatch):
        stored = []
        monkeypatch.setattr(cli.snl, "store_param", lambda key, value: stored.append((key, value)))

        code = cli.run("--login")

        assert code == 0
        assert stored == [("TELEGRAM_SESSION", "SESSION-STRING")]
        assert FakeTelegramClient.started == [(123, "x")]
        assert cli.loaded == [cli.snl.TELEGRAM_APP_VARS]

    def should_store_a_verified_refresh_token_after_spotify_login(self, cli, monkeypatch):
        stored = []
        opened = []
        verified = []
        monkeypatch.setenv("SPOTIPY_REDIRECT_URI", "http://127.0.0.1:0/callback.php")
        monkeypatch.setattr(cli.snl, "store_param", lambda key, value: stored.append((key, value)))
        monkeypatch.setattr(cli.snl.webbrowser, "open", lambda url: opened.append(url) or True)
        monkeypatch.setattr(cli.snl, "wait_for_oauth_callback", lambda server, state, timeout: "code-123")
        monkeypatch.setattr(
            cli.snl, "exchange_auth_code",
            lambda cid, sec, uri, code: "fresh-refresh" if (cid, sec, code) == ("x", "x", "code-123") else "",
        )
        monkeypatch.setattr(
            cli.snl, "mint_user_token",
            lambda cid, sec, refresh, **kwargs: verified.append((cid, sec, refresh)) or "access-tok",
        )

        code = cli.run("--spotify-login")

        assert code == 0
        assert cli.loaded == [cli.snl.SPOTIFY_LOGIN_VARS]
        assert len(opened) == 1 and opened[0].startswith(cli.snl.SPOTIFY_AUTHORIZE_URL)
        assert verified == [("x", "x", "fresh-refresh")]
        assert stored == [("SPOTIFY_REFRESH_TOKEN", "fresh-refresh")]

    def should_auto_login_to_spotify_and_continue_when_interactive_and_token_is_revoked(
        self, cli, monkeypatch, capsys
    ):
        stored = []
        monkeypatch.setattr(cli.snl, "is_interactive", lambda: True)
        monkeypatch.delenv("SPOTIPY_REDIRECT_URI", raising=False)
        monkeypatch.setattr(
            cli.snl, "load_env_via_shell",
            lambda keys: cli.loaded.append(keys)
            or (monkeypatch.setenv("SPOTIPY_REDIRECT_URI", "http://127.0.0.1:0/callback.php")
                if "SPOTIPY_REDIRECT_URI" in keys else None),
        )
        monkeypatch.setattr(cli.snl, "store_param", lambda key, value: stored.append((key, value)))
        monkeypatch.setattr(cli.snl.webbrowser, "open", lambda url: True)
        monkeypatch.setattr(cli.snl, "wait_for_oauth_callback", lambda server, state, timeout: "code-123")
        monkeypatch.setattr(cli.snl, "exchange_auth_code", lambda *args: "fresh-refresh")

        def mint(cid, sec, refresh, **kwargs):
            if refresh == "x":
                raise cli.snl.SpotifyAuthError("Spotify token rejected (Refresh token revoked)")
            return "fresh-access"

        monkeypatch.setattr(cli.snl, "mint_user_token", mint)

        code = cli.run("--dry-run")

        out = capsys.readouterr().out
        assert code == 0
        assert cli.loaded == [cli.snl.SPOTIFY_VARS, (cli.snl.SPOTIFY_REDIRECT_URI_VAR,)]
        assert stored == [("SPOTIFY_REFRESH_TOKEN", "fresh-refresh")]
        assert "A, B - Song 0" in out

    def should_not_auto_login_to_spotify_when_non_interactive(self, cli, monkeypatch, capsys):
        monkeypatch.setattr(
            cli.snl, "mint_user_token",
            lambda *args, **kwargs: (_ for _ in ()).throw(
                cli.snl.SpotifyAuthError("Spotify token rejected (Refresh token revoked)")
            ),
        )
        monkeypatch.setattr(cli.snl, "_authenticate_spotify", lambda: pytest.fail("must not auto-login"))

        code = cli.run("--dry-run")

        assert code == 1
        assert "snl-sync --spotify-login" in capsys.readouterr().err

    def should_not_auto_login_to_spotify_on_non_auth_token_error(self, cli, monkeypatch, capsys):
        monkeypatch.setattr(cli.snl, "is_interactive", lambda: True)
        monkeypatch.setattr(
            cli.snl, "mint_user_token",
            lambda *args, **kwargs: (_ for _ in ()).throw(
                cli.snl.SyncError("Spotify token request failed: HTTP 400 (Invalid client)")
            ),
        )
        monkeypatch.setattr(cli.snl, "_authenticate_spotify", lambda: pytest.fail("must not auto-login"))

        code = cli.run("--dry-run")

        assert code == 1
        assert "Invalid client" in capsys.readouterr().err

    def should_auto_login_to_telegram_and_continue_when_interactive_and_session_is_rejected(
        self, cli, monkeypatch
    ):
        stored = []
        monkeypatch.setattr(cli.snl, "is_interactive", lambda: True)
        monkeypatch.setattr(FakeTelegramClient, "authorized", False)
        monkeypatch.setattr(cli.snl, "store_param", lambda key, value: stored.append((key, value)))
        FakeTelegramClient.scripts.extend([[audio_reply("t0.mp3")], [audio_reply("t1.mp3")]])

        code = cli.run("--delay", "0")

        assert code == 0
        assert FakeTelegramClient.started == [(123, "x")]
        assert stored == [("TELEGRAM_SESSION", "SESSION-STRING")]
        assert sorted(p.name for p in cli.dest.iterdir()) == ["t0.mp3", "t1.mp3"]

    def should_not_auto_login_to_telegram_when_non_interactive(self, cli, monkeypatch, capsys):
        monkeypatch.setattr(FakeTelegramClient, "authorized", False)

        code = cli.run("--delay", "0")

        assert code == 1
        assert FakeTelegramClient.started == []
        assert "snl-sync --login" in capsys.readouterr().err

    @pytest.mark.parametrize(
        "args", [("--dry-run",), (), ("--login",), ("--spotify-login",)],
        ids=["dry-run", "sync", "login", "spotify-login"],
    )
    def should_exit_one_with_the_envify_message_when_the_credentials_do_not_load(
        self, cli, monkeypatch, capsys, args
    ):
        def refuse(keys):
            raise cli.snl.EnvifyError("keyguard cancelled\n")

        monkeypatch.setattr(cli.snl, "load_env_via_shell", refuse)

        code = cli.run(*args)

        err = capsys.readouterr().err
        assert code == 1
        assert "keyguard cancelled" in err
        assert "Traceback" not in err

    def should_say_so_when_envify_fails_without_a_message(self, cli, monkeypatch, capsys):
        def refuse(keys):
            raise cli.snl.EnvifyError("")

        monkeypatch.setattr(cli.snl, "load_env_via_shell", refuse)

        code = cli.run("--dry-run")

        assert code == 1
        assert "envify failed with no output" in capsys.readouterr().err

    def should_exit_one_without_a_traceback_when_the_envify_on_the_path_refuses(
        self, snl, tmp_path, monkeypatch, capsys
    ):
        monkeypatch.setattr(snl.urllib.request, "urlopen", refuse_network)
        stand_in = tmp_path / "stand_in" / "envify"
        stand_in.parent.mkdir()
        stand_in.write_text(ENVIFY_REFUSES)
        monkeypatch.setenv("PATH", f"{stand_in.parent}{os.pathsep}{os.environ['PATH']}")

        code = snl.main(["--dry-run", "--state", str(tmp_path / "state.json")])

        err = capsys.readouterr().err
        assert code == 1
        assert "keyguard cancelled" in err
        assert "Traceback" not in err
