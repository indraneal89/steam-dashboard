import argparse
import csv
import hmac
import math
import os
import re
import secrets
from pathlib import Path
from urllib.parse import urlsplit

from flask import Flask, Response, abort, redirect, render_template, request, url_for
from waitress import serve

from backlog import SIGNALS, signal_for, suggest
from display import duration, from_stamp, relative
from history import History, demo_report, tile_deltas
from genre_view import DEMO_GENRES, DEMO_LIBRARY, SPECIAL, genre_view, match_genres
from library_data import SORTS, STATUSES, SyncError, csv_text, import_csv, select_games
from playtime_charts import BUCKETS, in_bucket, summarize
from snapshot import DiskCache, Library
from steam_source import SteamSource
from store_genres import GenreCache, StaticGenres, StoreGenres


def private_origin(value):
    try:
        parts = urlsplit(value)
        host = parts.hostname or ""
        port = parts.port
        if (parts.scheme != "https" or not re.fullmatch(r"[\w.-]+\.ts\.net", host, re.ASCII)
                or parts.username is not None or parts.password is not None
                or parts.path not in ("", "/") or parts.query or parts.fragment or port == 0):
            raise ValueError
    except ValueError:
        raise argparse.ArgumentTypeError("Use the exact private HTTPS origin on your ts.net hostname.") from None
    return "https://" + host + (f":{port}" if port and port != 443 else "")


def create_app(library, source_name, port=8765, public_origin=None, genre_provider=None):
    genre_provider = genre_provider or StaticGenres()
    demo_history = demo_report(DEMO_LIBRARY, library.now().astimezone().date()) if source_name == "Synthetic demo" else None
    app = Flask(__name__)
    hosts = ["localhost", "127.0.0.1"]
    origins = {f"http://{host}:{port}" for host in hosts}
    if public_origin:
        hosts.append(urlsplit(public_origin).hostname)
        origins.add(public_origin)
    app.config.update(TRUSTED_HOSTS=hosts, MAX_CONTENT_LENGTH=8192, DEBUG=False)
    token = secrets.token_hex(32)

    @app.after_request
    def secure_response(response):
        response.headers.update({
            "Cache-Control": "no-store",
            "X-Content-Type-Options": "nosniff",
            # Preserve Origin on same-origin browser form posts while withholding cross-origin referrers.
            "Referrer-Policy": "same-origin",
            "Content-Security-Policy": "default-src 'none'; style-src 'self'; form-action 'self'; "
                                       "base-uri 'none'; frame-ancestors 'none'",
        })
        return response

    def filters(data):
        status = data.get("status", "")
        sort = data.get("sort", "title")
        genres = list(dict.fromkeys(value for value in data.getlist("genre")
                                    if value in SPECIAL or (value.startswith("g:") and len(value) <= 102)))
        return {"q": data.get("q", "")[:250], "status": status if status in STATUSES else "",
                "sort": sort if sort in SORTS else "title", "genre": genres[:100], "gsort": "unplayed" if data.get("gsort") == "unplayed" else "titles",
                "hours": data.get("hours") if data.get("hours") in BUCKETS else "",
                "signal": data.get("signal") if data.get("signal") in SIGNALS else ""}

    def selection(view, current):
        metadata = genre_view(view.games, genre_provider)
        games = select_games(view.games, current["q"], current["status"], current["sort"])
        if current["hours"]:
            games = [g for g in games if in_bucket(g, current["hours"])]
        if current["signal"]:
            now = library.now()
            games = [g for g in games if signal_for(g, now) == current["signal"]]
        return match_genres(games, metadata, current["genre"]), metadata

    @app.get("/")
    def index():
        current = filters(request.args)
        view = library.view()
        selected, metadata = selection(view, current)
        if current["gsort"] == "unplayed":
            metadata.bars.sort(key=lambda b: (b.unplayed_share is None, -(b.unplayed_share or 0), -b.total, b.label.casefold()))
        spacing = getattr(genre_provider, "spacing", None)
        genre_eta = math.ceil(metadata.coverage["pending"] * spacing / 60) if spacing is not None else None
        count = len(selected)
        pages = max(1, (count + 99) // 100)
        page = max(1, min(pages, request.args.get("page", 1, type=int)))
        start = (page - 1) * 100

        def list_url(**changes):
            return url_for("index", _anchor="game-list", **(current | changes))

        chips = []
        for key, default, lookup in (("q", "", {}), ("status", "", STATUSES), ("sort", "title", SORTS),
                                     ("hours", "", {k:v[2] for k,v in BUCKETS.items()}),
                                     ("signal", "", {k:v[0] for k,v in SIGNALS.items()})):
            value = current[key]
            if value != default:
                chips.append((lookup.get(value, value), list_url(**{key: default})))
        genre_names = dict(metadata.options)
        for value in current["genre"]:
            chips.append((genre_names.get(value, value), list_url(genre=[g for g in current["genre"] if g != value])))
        now = library.now()
        flags = {g.appid: signal_for(g, now) for g in view.games}
        signal_counts = {key: sum(flag == key for flag in flags.values()) for key in SIGNALS}
        suggestion = suggest(view.games, metadata, now, request.args.get("pick", 0, type=int))
        history = library.history.report if library.history is not None else demo_history
        deltas = tile_deltas(history, view.games, view.synced_at.astimezone().date()) if view.synced_at else {}
        return render_template("index.html", history=history, deltas=deltas, signals=SIGNALS, signal_counts=signal_counts, flags=flags,
                               suggestion=suggestion, games=selected[start:start + 100], view=view, current=current,
                               count=count, page=page, pages=pages, start=start, list_url=list_url, chips=chips,
                               page_links=sorted({1, pages, *range(max(1,page-2), min(pages,page+2)+1)}),
                               buckets=BUCKETS, next_minutes=max(0, math.ceil((900 - (now-view.synced_at).total_seconds()) / 60)) if view.synced_at else None,
                               duration=duration, from_stamp=from_stamp, relative=lambda t: relative(t, now), now=now,
                               genre_data=metadata, genre_eta=genre_eta, live_genres=isinstance(genre_provider, StoreGenres),
                               statuses=STATUSES, sorts=SORTS, source_name=source_name, token=token,
                               charts=summarize(view.games) if view.synced_at or view.partial else None)

    @app.get("/export.csv")
    def download():
        current = filters(request.args)
        view = library.view()
        if view.synced_at is None and not view.partial:
            return Response("No library data is available for export.", status=503, mimetype="text/plain")
        games, _ = selection(view, current)
        filename = "steam-games-partial.csv" if view.partial else "steam-games.csv"
        return Response("\ufeff" + csv_text(games), content_type="text/csv; charset=utf-8",
                        headers={"Content-Disposition": f'attachment; filename="{filename}"'})

    @app.post("/refresh")
    def refresh():
        origin = request.headers.get("Origin")
        if (request.headers.get("Sec-Fetch-Site") == "cross-site"
                or (origin is not None and origin not in origins)
                or not hmac.compare_digest(request.form.get("token", "").encode(), token.encode())):
            abort(403)
        library.view(force=True)
        return redirect(url_for("index", **filters(request.form)), code=303)

    return app


def main():
    parser = argparse.ArgumentParser(description="Private Steam library dashboard for Windows.")
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--demo", action="store_true", help="Use synthetic games entirely in memory.")
    modes.add_argument("--csv", type=Path, help="Use a local SteamDashboard CSV as the data source.")
    modes.add_argument("--steamid", help="Nonsecret SteamID64 (or set STEAM_ID64 for live mode).")
    parser.add_argument("--port", type=int, default=8765, help="Local loopback port (default 8765).")
    parser.add_argument("--tailnet-origin", type=private_origin, metavar="HTTPS_ORIGIN",
                        help="Allow the exact private Tailscale Serve origin in addition to localhost.")
    args = parser.parse_args()
    if not 1 <= args.port <= 65535:
        parser.error("Port must be between 1 and 65535.")
    if args.demo:
        library = Library(lambda: DEMO_LIBRARY)
        genre_provider = StaticGenres(DEMO_GENRES, "Demo genres and lookup states are fixed examples.")
        name = "Synthetic demo"
    elif args.csv:
        def load_csv():
            try:
                return import_csv(args.csv)
            except (OSError, csv.Error, UnicodeError, ValueError):
                raise SyncError("Could not read this CSV. Check its path and exported column format.") from None
        library = Library(load_csv)
        local_data = os.environ.get("LOCALAPPDATA")
        cached = GenreCache(Path(local_data) / "SteamDashboard" / "store-genres.sqlite3").load() if local_data else {}
        genre_provider = StaticGenres({key: record.info for key, record in cached.items()},
                                      "CSV mode uses previously cached genres and works offline.")
        name = "Local CSV"
    else:
        steamid = args.steamid or os.environ.get("STEAM_ID64", "")
        if not re.fullmatch(r"[0-9]{17}", steamid):
            parser.error("Set your 17-digit STEAM_ID64, or choose --demo or --csv.")
        local_data = os.environ.get("LOCALAPPDATA")
        if not local_data:
            parser.error("The runtime account needs a Windows local application data directory.")
        path = Path(local_data) / "SteamDashboard" / f"library-{steamid}.json"
        library = Library(SteamSource(steamid), DiskCache(path), history=History(path.parent / f"history-{steamid}.sqlite3"))
        genre_provider = StoreGenres(GenreCache(path.parent / "store-genres.sqlite3"))
        name = "Steam Web API"
    app = create_app(library, name, args.port, args.tailnet_origin, genre_provider)
    serve(app, host="127.0.0.1", port=args.port, expose_tracebacks=False)


if __name__ == "__main__":
    main()
