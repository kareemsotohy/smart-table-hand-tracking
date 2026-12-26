"""dev_server.py --games: the adapter tag is injected into served pages, files stay unchanged."""

import http.server
import json
import threading
import urllib.error
import urllib.parse
import urllib.request

import pytest

pytest.importorskip("websockets")

from adapter.dev_server import ADAPTER_TAG, config_for, inject_adapter, make_games_handler  # noqa: E402


def test_injects_right_after_head():
    html = b'<!DOCTYPE html><html lang="ar"><HEAD data-x="1"><title>t</title></head><body>'
    out = inject_adapter(html)
    assert out == (b'<!DOCTYPE html><html lang="ar"><HEAD data-x="1">' + ADAPTER_TAG +
                   b"<title>t</title></head><body>")


def test_header_tag_is_not_mistaken_for_head():
    out = inject_adapter(b"<html><header>x</header><head></head>")
    assert out.index(ADAPTER_TAG) == len(b"<html><header>x</header><head>")


def test_without_head_after_html_or_at_start():
    assert inject_adapter(b"<html><body>x") == b"<html>" + ADAPTER_TAG + b"<body>x"
    assert inject_adapter(b"<p>x") == ADAPTER_TAG + b"<p>x"


def test_config_goes_first_and_cannot_close_the_script():
    out = inject_adapter(b"<head>", {"note": "</script><b>"})
    assert out.startswith(b"<head><script>window.HandAdapterConfig = ")
    assert out.endswith(ADAPTER_TAG)
    assert out.count(b"</script>") == 2                # ours only
    config = out[len(b"<head><script>window.HandAdapterConfig = "):out.index(b";</script>")]
    assert json.loads(config) == {"note": "</script><b>"}


def test_config_for_merges_star_and_file():
    configs = {"*": {"dwellMs": 800, "mode": "all"}, "a.html": {"mode": "first"}}
    assert config_for(configs, "a.html") == {"dwellMs": 800, "mode": "first"}
    assert config_for(configs, "b.html") == {"dwellMs": 800, "mode": "all"}
    assert config_for(None, "a.html") is None
    assert config_for({"a.html": {}}, "a.html") is None


@pytest.fixture
def served(tmp_path):
    games = tmp_path / "games"
    games.mkdir()
    (games / "my game.html").write_bytes(b"<html><head><title>g</title></head><body>hi</body></html>")
    (games / "pic.txt").write_bytes(b"not html")
    (tmp_path / "secret.txt").write_bytes(b"secret")
    handler = make_games_handler(games, game_configs={"my game.html": {"mode": "all"}})
    httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    yield games, f"http://127.0.0.1:{httpd.server_address[1]}"
    httpd.shutdown()
    httpd.server_close()


def get(url):
    with urllib.request.urlopen(url) as r:
        return r.status, r.headers, r.read()


def test_serves_games_with_the_adapter_and_leaves_files_alone(served):
    games, base = served
    before = (games / "my game.html").read_bytes()
    status, headers, body = get(base + "/games/" + urllib.parse.quote("my game.html"))
    assert status == 200 and headers["Cache-Control"] == "no-store"
    assert headers["Content-Type"].startswith("text/html")
    assert b'window.HandAdapterConfig = {"mode": "all"};' in body
    assert body.index(ADAPTER_TAG) < body.index(b"<title>")
    assert (games / "my game.html").read_bytes() == before
    assert get(base + "/games/pic.txt")[2] == b"not html"          # other files as they are


def test_the_adapter_script_comes_from_the_adapter_folder(served):
    _, base = served
    status, _, body = get(base + "/hand-adapter.js")
    assert status == 200 and b"window.HandAdapter" in body


def test_lists_games_and_refuses_paths_outside(served):
    _, base = served
    assert b"my%20game.html" in get(base + "/games/")[2]
    for path in ["/games/../secret.txt", "/games/%2e%2e/secret.txt", "/games/nope.html"]:
        with pytest.raises(urllib.error.HTTPError) as e:
            get(base + path)
        assert e.value.code == 404


def test_nested_index_and_relative_options(served):
    games, base = served
    folder = games / "A & B"
    folder.mkdir()
    (folder / "index.html").write_bytes(b"<head></head>")
    body = get(base + "/games/")[2]
    assert b'A &amp; B' in body
    assert b'/games/A%20%26%20B/index.html' in body
    assert ADAPTER_TAG in get(base + "/games/A%20%26%20B/index.html")[2]
    options = {"*": {"tap": "select"}, "index.html": {"mode": "all"},
               "A & B/index.html": {"mode": "movement"}}
    assert config_for(options, "A & B/index.html") == {"mode": "movement", "tap": "select"}
