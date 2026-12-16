import logging
import shutil
import zipfile
from importlib.metadata import version
from io import BytesIO
from typing import Any, AsyncIterator, Iterator

import pytest
from PIL import Image
from starlette.testclient import TestClient

from pimpmyrice import commands as c
from pimpmyrice.config_paths import MODULES_DIR, UPLOADS_DIR
from pimpmyrice.daemon import api
from pimpmyrice.daemon.app import create_app
from pimpmyrice.daemon.context import DaemonContext, _subject
from pimpmyrice.daemon.queue import Job
from pimpmyrice.daemon.uploads import save_upload
from pimpmyrice.dispatch import COMMAND_ROUTE, read_events
from pimpmyrice.exceptions import CommandFailed
from pimpmyrice.files import create_config_dirs
from pimpmyrice.logger import request_id
from pimpmyrice.progress import ModuleProgress
from pimpmyrice.protocol import Hello, encode
from pimpmyrice.results import (
    ApplyResult,
    ArchiveResult,
    GenResult,
    PalettesResult,
    ThemeDictResult,
    ThemeFileResult,
    ThemeImportResult,
    ThemeUpdateResult,
)
from tests.helpers import EXAMPLE, example_theme, write_module

TOKEN = "route-test-token"
AUTH = {"Authorization": f"Bearer {TOKEN}"}


@pytest.fixture
def ctx() -> Iterator[DaemonContext]:
    create_config_dirs()
    context = DaemonContext(tray=None)
    yield context
    for name in [n for n in context.tm.themes if n.startswith("route_")]:
        context.tm.store.delete(name)
    for name in [n for n in context.tm.mm.modules if n.startswith("route_")]:
        shutil.rmtree(MODULES_DIR / name, ignore_errors=True)


@pytest.fixture
def stops() -> list[None]:
    """One item for each shutdown the app asked for."""
    return []


@pytest.fixture
def client(ctx: DaemonContext, stops: list[None]) -> Iterator[TestClient]:
    """The daemon's app with its lifespan, without the file watcher."""
    app = create_app(ctx, TOKEN, lambda: stops.append(None), watch=False)
    with TestClient(app, base_url="http://127.0.0.1") as test_client:
        yield test_client


def post(
    client: TestClient,
    command: c.Command | dict[str, str],
    client_version: str | None = None,
) -> Iterator[bytes]:
    """The response body of a command, as `pimp` sends it."""
    body = {
        "version": client_version or version("pimpmyrice"),
        "source": "cli",
        "command": command if isinstance(command, dict) else command.model_dump(),
    }
    with client.stream("POST", COMMAND_ROUTE, json=body, headers=AUTH) as response:
        assert response.status_code == 200
        yield from response.iter_bytes()


def test_a_command_streams_progress_and_its_result(
    ctx: DaemonContext, client: TestClient
) -> None:
    ctx.tm.store.save(example_theme("route_apply"))
    ctx.tm.mm.load_module(write_module("route_ok"))
    events: list[ModuleProgress] = []

    command = c.ThemeSet(theme="route_apply", modules=["route_ok"])
    result = read_events(post(client, command), events.append)

    assert isinstance(result, ApplyResult)
    assert [m.name for m in result.modules] == ["route_ok"]
    assert [(e.module, e.status) for e in events] == [
        ("route_ok", "started"),
        ("route_ok", "finished"),
    ]

    # a failed apply still reports its modules
    ctx.tm.mm.load_module(write_module("route_boom", "boom"))
    command = c.ThemeSet(theme="route_apply", modules=["route_boom"])
    with pytest.raises(CommandFailed, match="every module failed") as failed:
        read_events(post(client, command), lambda _: None)
    assert isinstance(failed.value.result, ApplyResult)
    assert failed.value.result.modules[0].error == "boom"


def test_activity_lists_the_commands_that_ran_with_their_errors(
    ctx: DaemonContext, client: TestClient
) -> None:
    ctx.tm.store.save(example_theme("route_history"))
    ctx.tm.mm.load_module(write_module("route_hist_ok"))
    ctx.tm.mm.load_module(write_module("route_hist_boom", "boom"))

    command = c.ThemeSet(
        theme="route_history", modules=["route_hist_ok", "route_hist_boom"]
    )
    read_events(post(client, command), lambda _: None)
    with pytest.raises(Exception, match='theme "route_gone" not found'):
        read_events(post(client, c.ThemeSet(theme="route_gone")), lambda _: None)
    # reads stay out
    read_events(post(client, c.ThemeList()), lambda _: None)

    response = client.get("/v1/activity", headers=AUTH)
    assert response.status_code == 200
    applied, missing = response.json()["commands"][-2:]
    assert applied["command"] == "theme set"
    assert applied["source"] == "cli"
    assert applied["status"] == "failed"
    assert applied["errors"] == ["[route_hist_boom] boom"]
    assert missing["status"] == "failed"
    [error] = missing["errors"]
    assert error.startswith('theme "route_gone" not found')
    assert missing["id"] > applied["id"]
    assert missing["started"] >= applied["started"]
    assert (applied["subject"], missing["subject"]) == (
        "route_history dark",
        "route_gone",
    )

    # a restarted daemon reads the list back, and numbers after it
    restarted = DaemonContext(tray=None)
    assert restarted.history[-1].id == missing["id"]
    assert next(restarted._ids) > missing["id"]


@pytest.mark.asyncio
async def test_activity_keeps_the_watcher_errors_and_leaves_previews_out(
    ctx: DaemonContext,
) -> None:
    await ctx.start(watch=False)
    try:
        # the watcher's jobs have no client
        await ctx._run(Job(901, c.ThemeSet(theme="route_gone"), "watcher"))
        await ctx._run(Job(902, c.ThemePreview(theme="route_gone", file={}), "app"))
        logging.getLogger("pimpmyrice.test").error("outside any command")
    finally:
        await ctx.stop()

    record = ctx.history[-1]
    assert (record.id, record.source, record.status) == (901, "watcher", "failed")
    assert all(r.id != 902 for r in ctx.history)
    [error] = record.errors
    assert error.startswith('theme set failed: theme "route_gone" not found')
    assert not ctx._errors.lines


def test_activity_subjects_name_what_a_command_acted_on() -> None:
    assert (
        _subject(c.ThemeImport(archive="upload:x"), ThemeImportResult(name="a_2"))
        == "a_2"
    )
    renamed = ThemeUpdateResult(name="new")
    assert _subject(c.ThemeUpdate(theme="old", file={}), renamed) == "new"
    # credentials in a source stay out of the cache file
    install = c.ModuleInstall(sources=["https://alice:secret@example.com/mod"])
    assert "secret" not in (_subject(install, None) or "")
    # a name filter names nothing
    assert _subject(c.Random(name="dark"), None) is None
    assert _subject(c.StyleSet(name="rounded", style={}), None) == "rounded"


def test_logs_replay_and_errors_raise(
    ctx: DaemonContext, client: TestClient, caplog: pytest.LogCaptureFixture
) -> None:
    ctx.tm.store.save(example_theme("route_tagged"))

    with caplog.at_level(logging.INFO):
        command = c.TagsAdd(themes=["route_tagged", "route_gone"], tags=["warm"])
        assert read_events(post(client, command), lambda _: None) is None
    assert 'tag "warm" added to theme "route_tagged"' in caplog.text
    assert 'theme "route_gone" not found' in caplog.text

    with pytest.raises(Exception, match='did you mean "route_tagged"'):
        read_events(post(client, c.ThemeShow(theme="route_taged")), lambda _: None)


@pytest.mark.asyncio
async def test_a_command_that_ends_before_its_response_keeps_its_logs() -> None:
    stream = api.CommandStream()
    stream.log_key = "command-early"
    token = request_id.set("command-early")
    try:
        logging.getLogger("pimpmyrice.test").warning("logged before the response")
    finally:
        request_id.reset(token)
    stream.end()

    body = b"".join([chunk async for chunk in stream.events()])
    assert b"logged before the response" in body
    assert stream not in logging.getLogger().handlers


def test_another_core_version_does_not_run(client: TestClient) -> None:
    # a command this daemon does not know, from a newer pimp
    newer = {"command": "theme fly"}
    with pytest.raises(Exception, match="pimp daemon restart"):
        read_events(post(client, newer, client_version="9.9.9"), lambda _: None)

    # a daemon that answers with another version stops the client too
    with pytest.raises(Exception, match="pimp daemon restart"):
        read_events([encode(Hello(version="0.0.1"))], lambda _: None)


def test_every_route_checks_the_token(
    ctx: DaemonContext,
    client: TestClient,
    stops: list[None],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ctx.tm.store.save(example_theme("route_wall"))

    async def no_events(_: str | None) -> AsyncIterator[bytes]:
        yield b""

    monkeypatch.setattr(ctx.events, "follow", no_events)
    command = {"source": "app", "command": {"command": "info"}}
    image = EXAMPLE.read_bytes()
    upload_id = save_upload(image)
    routes: list[tuple[str, str, dict[str, Any], bool]] = [
        ("GET", "/v1/hello", {}, False),
        ("POST", "/v1/command", {"json": command}, False),
        ("GET", "/v1/events", {}, True),
        ("GET", "/v1/activity", {}, False),
        ("GET", "/v1/themes/route_wall/wallpaper", {}, True),
        ("GET", f"/v1/uploads/{upload_id}", {}, True),
        (
            "POST",
            "/v1/uploads",
            {"content": image, "headers": {"Content-Type": "image/jpeg"}},
            False,
        ),
        ("POST", "/v1/shutdown", {}, False),
    ]
    for method, url, options, takes_query in routes:
        headers = options.pop("headers", {})

        def status(auth: dict[str, str], query: str = "") -> int:
            response = client.request(
                method, url + query, headers={**headers, **auth}, **options
            )
            code: int = response.status_code
            return code

        assert status({}) == 401, url
        assert status({"Authorization": "Bearer wrong"}) == 401, url
        assert status({"Authorization": TOKEN}) == 401, url
        # `EventSource` and `<img src>` cannot set headers
        assert status({}, f"?token={TOKEN}") == (200 if takes_query else 401), url
        assert not stops, url
        assert status(AUTH) in (200, 201, 202), url

    # only the last request stopped the daemon
    assert stops == [None]


def test_archives_download_as_attachments(
    ctx: DaemonContext, client: TestClient
) -> None:
    ctx.tm.store.save(example_theme("route_share"))
    result = read_events(post(client, c.ThemeShare(theme="route_share")), print)
    assert isinstance(result, ArchiveResult)

    url = f"/v1/archives/{result.id}"
    response = client.get(url, headers=AUTH)
    assert response.status_code == 200
    assert response.headers["content-type"] == "application/zip"
    disposition = response.headers["content-disposition"]
    assert disposition == 'attachment; filename="route_share.zip"'
    with zipfile.ZipFile(BytesIO(response.content)) as archive:
        assert "themes/route_share/theme.yaml" in archive.namelist()

    assert client.get(url).status_code == 401
    assert client.get(f"{url}?token={TOKEN}").status_code == 401
    for missing in ("0" * 32, "g" * 32, "not-an-id"):
        response = client.get(f"/v1/archives/{missing}", headers=AUTH)
        assert response.status_code == 404, missing
        assert response.json()["error"] == "archive not found"


def test_hello_and_unknown_prefixes(client: TestClient) -> None:
    hello = client.get("/v1/hello", headers=AUTH).json()
    assert hello == {"version": version("pimpmyrice"), "api": [1], "idle": True}

    for url in ("/v2/hello", "/v1/nothing", "/"):
        response = client.get(url)
        assert response.status_code == 404, url
        assert response.json()["api"] == [1]


def test_wallpapers_follow_the_mode_and_answer_unchanged(
    ctx: DaemonContext, client: TestClient
) -> None:
    ctx.tm.store.save(example_theme("route_wall"))
    url = "/v1/themes/route_wall/wallpaper"

    full = client.get(url, params={"mode": "dark"}, headers=AUTH)
    assert full.status_code == 200
    assert full.content == EXAMPLE.read_bytes()
    assert full.headers["last-modified"]
    # a missing mode falls back to the theme's wallpaper
    assert client.get(url, params={"mode": "nope"}, headers=AUTH).content == (
        full.content
    )

    thumb = client.get(url, params={"size": "thumb"}, headers=AUTH)
    assert thumb.status_code == 200
    with Image.open(BytesIO(thumb.content)) as img:
        assert max(img.size) <= 512

    etag = {"If-None-Match": thumb.headers["etag"]}
    again = client.get(url, params={"size": "thumb"}, headers={**AUTH, **etag})
    assert again.status_code == 304
    assert again.content == b""

    assert client.get(url, params={"size": "huge"}, headers=AUTH).status_code == 400
    gone = client.get("/v1/themes/route_none/wallpaper", headers=AUTH)
    assert gone.status_code == 404


def jpeg_with_exif() -> bytes:
    """A 40x20 JPEG whose EXIF turns it upright and says where it was taken."""
    image = Image.new("RGB", (40, 20), "#ff0000")
    exif = Image.Exif()
    exif[0x0112] = 6  # Orientation: rotate 90 degrees clockwise
    exif[0x010F] = "PhoneMaker"  # Make
    exif.get_ifd(0x8825)[2] = (45.0, 30.0, 0.0)  # GPSLatitude
    buffer = BytesIO()
    image.save(buffer, format="JPEG", exif=exif)
    return buffer.getvalue()


def test_uploads_lose_their_metadata_and_feed_gen(client: TestClient) -> None:
    data = jpeg_with_exif()
    with Image.open(BytesIO(data)) as original:
        assert original.getexif()

    headers = {**AUTH, "Content-Type": "image/jpeg"}
    response = client.post("/v1/uploads", content=data, headers=headers)
    assert response.status_code == 201
    upload_id = response.json()["id"]

    [stored] = UPLOADS_DIR.glob(f"{upload_id}/*")
    with Image.open(stored) as img:
        assert not img.getexif()
        assert "exif" not in img.info
        # the orientation went into the pixels
        assert img.size == (20, 40)

    shown = client.get(f"/v1/uploads/{upload_id}?token={TOKEN}")
    assert shown.status_code == 200
    assert shown.content == stored.read_bytes()
    missing = client.get(f"/v1/uploads/{'0' * 32}", headers=AUTH)
    assert missing.status_code == 404

    command = c.Gen(images=[f"upload:{upload_id}"], name="route_upload")
    result = read_events(post(client, command), lambda _: None)
    assert isinstance(result, GenResult)
    assert result.themes == ["route_upload"]
    # the theme's folder gets a readable name for the image
    file = read_events(post(client, c.ThemeFileGet(theme="route_upload")), print)
    assert isinstance(file, ThemeFileResult)
    assert file.file["wallpaper"] == {"path": "wallpaper.jpg"}

    # an id the daemon does not hold fails with the reason
    gone = c.Gen(images=[f"upload:{'0' * 32}"])
    with pytest.raises(CommandFailed, match="uploads go after an hour unused"):
        read_events(post(client, gone), lambda _: None)


def test_uploads_replace_wallpapers_and_feed_palettes(
    ctx: DaemonContext, client: TestClient
) -> None:
    ctx.tm.store.save(example_theme("route_replace"))
    headers = {**AUTH, "Content-Type": "image/jpeg"}
    response = client.post("/v1/uploads", content=jpeg_with_exif(), headers=headers)
    upload = f"upload:{response.json()['id']}"

    generate = c.PaletteGenerate(theme="route_replace", image=upload)
    palettes = read_events(post(client, generate), lambda _: None)
    assert isinstance(palettes, PalettesResult)
    assert palettes.palettes

    read = read_events(post(client, c.ThemeFileGet(theme="route_replace")), print)
    assert isinstance(read, ThemeFileResult)
    file = read.file
    file["modes"]["dark"]["wallpaper"] = {"path": upload, "mode": "fit"}
    # an editor's draft reads the upload too
    resolved = read_events(
        post(client, c.ThemeDict(theme="route_replace", mode="dark", file=file)),
        print,
    )
    assert isinstance(resolved, ThemeDictResult)
    assert "upload:" not in resolved.theme_dict["wallpaper"]["path"]
    update = c.ThemeUpdate(theme="route_replace", file=file)
    assert read_events(post(client, update), print) is not None

    saved = ctx.tm.themes["route_replace"]
    assert saved.wallpaper.path.name == "example.jpg"
    dark = saved.modes["dark"].wallpaper
    assert dark is not None
    assert dark.path == saved.path / "wallpaper.jpg"
    assert dark.mode == "fit"


def test_share_files_upload_for_import(ctx: DaemonContext, client: TestClient) -> None:
    ctx.tm.store.save(example_theme("route_shared"))
    shared = read_events(post(client, c.ThemeShare(theme="route_shared")), print)
    assert isinstance(shared, ArchiveResult)
    data = client.get(f"/v1/archives/{shared.id}", headers=AUTH).content

    headers = {**AUTH, "Content-Type": "application/zip"}
    response = client.post("/v1/uploads", content=data, headers=headers)
    assert response.status_code == 201
    command = c.ThemeImport(archive=f"upload:{response.json()['id']}")
    result = read_events(post(client, command), print)
    assert isinstance(result, ThemeImportResult)
    assert result.name == "route_shared_2"

    not_zip = client.post("/v1/uploads", content=b"nope", headers=headers)
    assert not_zip.status_code == 400


def test_uploads_must_be_small_images(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    headers = {**AUTH, "Content-Type": "image/jpeg"}
    not_image = client.post("/v1/uploads", content=b"nope", headers=headers)
    assert not_image.status_code == 400
    text = {**AUTH, "Content-Type": "text/plain"}
    assert client.post("/v1/uploads", content=b"nope", headers=text).status_code == 415

    monkeypatch.setattr(api, "MAX_UPLOAD_BYTES", 100)
    big = EXAMPLE.read_bytes()
    assert client.post("/v1/uploads", content=big, headers=headers).status_code == 413

    # without Content-Length the body is counted as it arrives
    def chunks() -> Iterator[bytes]:
        yield big

    chunked = client.post("/v1/uploads", content=chunks(), headers=headers)
    assert chunked.status_code == 413


def test_the_event_stream_resumes_from_last_event_id(
    ctx: DaemonContext, client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    resumed: list[str | None] = []

    async def follow(last_event_id: str | None) -> AsyncIterator[bytes]:
        resumed.append(last_event_id)
        yield b"data: {}\n\n"

    monkeypatch.setattr(ctx.events, "follow", follow)
    response = client.get(
        "/v1/events", params={"token": TOKEN}, headers={"Last-Event-ID": "1-2"}
    )
    assert response.headers["content-type"].startswith("text/event-stream")
    assert resumed == ["1-2"]
