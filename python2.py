import argparse
import csv
import datetime
import json
import os
import re
import sys
import tempfile
from collections import defaultdict
from urllib.parse import urlsplit, urlunsplit

import yt_dlp


if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")


def get_output_dir():
    configured_dir = os.environ.get("OUTPUT_DIR")
    if configured_dir:
        return os.path.abspath(configured_dir)
    base_dir = (
        tempfile.gettempdir()
        if os.environ.get("VERCEL")
        else os.path.dirname(os.path.abspath(__file__))
    )
    return os.path.join(base_dir, "output")


OUTPUT_DIR = get_output_dir()


def format_number(value):
    try:
        return f"{int(value):,}"
    except (TypeError, ValueError):
        return "namoshakhas"


def build_url(query):
    query = query.strip()
    if not query:
        raise RuntimeError("Name kanal vared nashode ast.")

    if query.startswith("@"):
        handle = query[1:]
        if not handle or any(character in handle for character in "/?#") or any(
            character.isspace() for character in handle
        ):
            raise RuntimeError("Handle kanal معتبر نیست.")
        return f"https://www.youtube.com/@{handle}/videos"

    if re.match(r"^https?://", query, re.I):
        try:
            parts = urlsplit(query)
            hostname = (parts.hostname or "").lower()
            port = parts.port
        except ValueError as error:
            raise RuntimeError("Link YouTube معتبر نیست.") from error
        is_youtube_host = (
            hostname == "youtu.be"
            or hostname == "youtube.com"
            or hostname.endswith(".youtube.com")
        )
        if (
            not is_youtube_host
            or parts.username
            or parts.password
            or port not in (None, 80, 443)
        ):
            raise RuntimeError("Faghat link kanal YouTube ra vared konid.")

        if any(
            path in parts.path
            for path in ("/@", "/channel/", "/c/", "/user/")
        ) and not any(
            parts.path.rstrip("/").endswith(suffix)
            for suffix in ("/videos", "/shorts", "/streams")
        ):
            parts = parts._replace(
                path=parts.path.rstrip("/") + "/videos",
                query="",
                fragment="",
            )
        return urlunsplit(parts)

    return f"ytsearch1:{query} YouTube channel"


def extract_channel(youtube_url, limit):
    options = {
        "quiet": True,
        "no_warnings": True,
        "extract_flat": "in_playlist",
        "skip_download": True,
    }
    if limit:
        options["playlist_items"] = f"1-{limit}"

    try:
        with yt_dlp.YoutubeDL(options) as youtube:
            result = youtube.extract_info(youtube_url, download=False)
    except yt_dlp.utils.DownloadError as error:
        error_text = str(error).lower()
        missing_videos_tab = (
            "does not have a videos tab" in error_text
            or ("/videos:" in error_text and "http error 404" in error_text)
        )
        if not missing_videos_tab:
            raise
        shorts_url = re.sub(r"/videos/?$", "/shorts", youtube_url.rstrip("/"))
        with yt_dlp.YoutubeDL(options) as youtube:
            result = youtube.extract_info(shorts_url, download=False)
        if result:
            result["_requested_tab"] = "shorts"
            result["_missing_videos_tab"] = True

    if not result:
        raise RuntimeError("Etelaate kanal peyda Nashod.")

    if youtube_url.startswith("ytsearch"):
        channel_url = result.get("channel_url") or result.get("uploader_url")
        if not channel_url:
            raise RuntimeError("Kanal yaft nashod.")
        channel_url = channel_url.rstrip("/") + "/videos"
        return extract_channel(channel_url, limit)

    return result


def get_channel_avatar(data):
    thumbnails = data.get("thumbnails") or []
    candidates = []
    for thumbnail in thumbnails:
        if not isinstance(thumbnail, dict):
            continue
        url = thumbnail.get("url")
        if not isinstance(url, str):
            continue
        try:
            parsed_url = urlsplit(url)
        except ValueError:
            continue
        hostname = (parsed_url.hostname or "").lower()
        if parsed_url.scheme != "https" or not hostname.endswith(
            (".ggpht.com", ".googleusercontent.com")
        ):
            continue
        preference = 1 if thumbnail.get("id") == "avatar_uncropped" else 0
        try:
            dimensions = int(thumbnail.get("width") or 0) * int(
                thumbnail.get("height") or 0
            )
        except (TypeError, ValueError):
            dimensions = 0
        candidates.append((preference, dimensions, url))
    if candidates:
        return max(candidates)[2]
    return None


def channel_base_url(channel_link):
    parts = urlsplit(channel_link)
    if parts.scheme not in {"http", "https"} or not parts.netloc:
        return ""
    path = re.sub(r"/(videos|shorts|streams|about|featured|playlists)/?$", "", parts.path)
    return urlunsplit((parts.scheme, parts.netloc, path.rstrip("/"), "", ""))


def collect_video_entries(data, channel_link, requested_url, limit):
    requested_tab = (
        data.get("_requested_tab")
        or (
            "shorts"
            if re.search(r"/shorts/?$", urlsplit(requested_url).path, re.I)
            else "videos"
        )
    )
    tab_data = {requested_tab: data}
    shorts_error = None
    base_url = channel_base_url(channel_link)

    if base_url:
        tabs_to_fetch = ("shorts",) if data.get("_missing_videos_tab") else ("videos", "shorts")
        for tab in tabs_to_fetch:
            if tab in tab_data:
                continue
            try:
                tab_data[tab] = extract_channel(f"{base_url}/{tab}", limit)
            except yt_dlp.utils.DownloadError as error:
                if tab == "shorts":
                    shorts_error = str(error)
                elif not data.get("entries"):
                    raise
    elif requested_tab != "shorts":
        shorts_error = "Kanal URL baraye peyda kardan tab Shorts mojood nist."

    entries_by_id = {}
    for tab, tab_result in tab_data.items():
        for entry in tab_result.get("entries") or []:
            if not entry:
                continue
            if tab == "shorts":
                entry["is_short"] = True
            video_id = entry.get("id")
            if not video_id:
                video_url = entry.get("webpage_url") or entry.get("url") or ""
                match = re.search(
                    r"(?:shorts/|watch\?v=|youtu\.be/)([^?&/]+)",
                    video_url,
                )
                video_id = match.group(1) if match else video_url
            if not video_id:
                video_id = (entry.get("title"), entry.get("upload_date"))

            existing = entries_by_id.get(video_id)
            if existing is None:
                entries_by_id[video_id] = entry
            else:
                existing.update(entry)
                if tab == "shorts":
                    existing["is_short"] = True

    return list(entries_by_id.values()), shorts_error


def enrich_entries(entries):
    missing = [entry for entry in entries if entry.get("url")]
    if not missing:
        return

    options = {
        "quiet": True,
        "no_warnings": True,
        "skip_download": True,
    }
    with yt_dlp.YoutubeDL(options) as youtube:
        for entry in missing:
            try:
                detail = youtube.extract_info(entry["url"], download=False)
                entry["upload_date"] = detail.get("upload_date") or entry.get("upload_date")
                entry["timestamp"] = detail.get("timestamp") or entry.get("timestamp")
                entry["release_timestamp"] = detail.get("release_timestamp")
                entry["duration"] = detail.get("duration")
                entry["webpage_url"] = detail.get("webpage_url") or entry.get("webpage_url")
                entry["like_count"] = detail.get("like_count")
                entry["comment_count"] = detail.get("comment_count")
                entry["live_status"] = detail.get("live_status")
                entry["was_live"] = detail.get("was_live")
                entry["is_live"] = detail.get("is_live")
                entry["view_count"] = (
                    detail.get("view_count")
                    if detail.get("view_count") is not None
                    else entry.get("view_count")
                )
            except yt_dlp.utils.DownloadError:
                continue


def get_subscriber_count(channel_link):
    if not channel_link or channel_link == "namoshakhas":
        return None

    candidates = [channel_link]
    if not channel_link.endswith("/about"):
        candidates.append(channel_link.rstrip("/") + "/about")

    for candidate in candidates:
        options = {
            "quiet": True,
            "no_warnings": True,
            "extract_flat": "in_playlist",
            "skip_download": True,
            "playlist_items": "1",
        }
        with yt_dlp.YoutubeDL(options) as youtube:
            try:
                data = youtube.extract_info(candidate, download=False)
            except yt_dlp.utils.DownloadError:
                continue

        subscriber_count = (
            data.get("channel_follower_count")
            or data.get("uploader_follower_count")
        )
        if subscriber_count is not None:
            return subscriber_count

        for entry in data.get("entries") or []:
            subscriber_count = (
                entry.get("channel_follower_count")
                or entry.get("uploader_follower_count")
            )
            if subscriber_count is not None:
                return subscriber_count

    return None


def is_short(entry):
    if entry.get("is_short"):
        return True

    url = (
        entry.get("webpage_url")
        or entry.get("original_url")
        or entry.get("url")
        or ""
    )
    return "/shorts/" in url


def is_live(entry):
    live_status = str(entry.get("live_status") or "").lower()
    return bool(
        entry.get("is_live")
        or entry.get("was_live")
        or live_status in {"is_live", "is_upcoming", "was_live"}
    )


def get_entry_date(entry):
    upload_date = entry.get("upload_date")
    if upload_date and len(str(upload_date)) == 8:
        try:
            return datetime.datetime.strptime(str(upload_date), "%Y%m%d")
        except ValueError:
            pass

    timestamp = entry.get("timestamp") or entry.get("release_timestamp")
    if timestamp:
        try:
            return datetime.datetime.fromtimestamp(int(timestamp))
        except (TypeError, ValueError, OSError):
            pass
    return None


def safe_name(value):
    name = re.sub(r'[<>:"/\\\\|?*]', "_", str(value))
    name = re.sub(r"\s+", "_", name).strip(" .")
    return name or "channel"


def save_results(title, channel_id, channel_link, subscriber_count, entries, summary):
    output_dir = OUTPUT_DIR
    os.makedirs(output_dir, exist_ok=True)
    stamp = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
    base = f"{safe_name(title)}_{stamp}"
    csv_path = os.path.join(output_dir, base + ".csv")

    fields = [
        "title", "type", "url", "upload_date", "duration_seconds",
        "view_count", "like_count", "comment_count", "like_view_ratio",
    ]
    with open(csv_path, "w", newline="", encoding="utf-8-sig") as csv_file:
        writer = csv.DictWriter(csv_file, fieldnames=fields)
        writer.writeheader()
        for entry in entries:
            date = get_entry_date(entry)
            views = entry.get("view_count")
            likes = entry.get("like_count")
            ratio = None
            if views and likes is not None:
                ratio = round((int(likes) / int(views)) * 100, 4)
            writer.writerow({
                "title": entry.get("title") or "namoshakhas",
                "type": "LIVE" if is_live(entry) else ("SHORT" if is_short(entry) else "Mamuli"),
                "url": entry.get("webpage_url") or entry.get("url") or "",
                "upload_date": date.isoformat() if date else "",
                "duration_seconds": entry.get("duration"),
                "view_count": views,
                "like_count": likes,
                "comment_count": entry.get("comment_count"),
                "like_view_ratio": ratio,
            })

    json_path = os.path.join(output_dir, base + ".json")
    report = {
        "channel": {
            "title": title,
            "id": channel_id,
            "link": channel_link,
            "subscriber_count": subscriber_count,
        },
        "summary": summary,
        "entries": entries,
    }
    with open(json_path, "w", encoding="utf-8") as json_file:
        json.dump(report, json_file, ensure_ascii=False, indent=2)

    return csv_path, json_path


def create_chart(title, monthly):
    try:
        import matplotlib.pyplot as plt
    except ImportError:
        print("Matplotlib nasb nist. Baraye chart: python -m pip install matplotlib")
        return None

    months = sorted(month for month in monthly if month != "namoshakhas")
    if not months:
        print("Chart sakhte nashod: tarihi baraye videoha mojood nist.")
        return None
    counts = [monthly[month]["videos"] for month in months]
    views = [monthly[month]["views"] for month in months]
    fig, (axis_counts, axis_views) = plt.subplots(2, 1, figsize=(12, 8))
    axis_counts.plot(months, counts, marker="o")
    axis_counts.set_title(f"{title} - Tedad video/month")
    axis_counts.set_ylabel("Tedad")
    axis_counts.grid(True, alpha=0.3)
    axis_views.plot(months, views, marker="o", color="orange")
    axis_views.set_title(f"{title} - Bazdid/month")
    axis_views.set_ylabel("Bazdid")
    axis_views.tick_params(axis="x", rotation=45)
    axis_views.grid(True, alpha=0.3)
    fig.tight_layout()

    output_dir = OUTPUT_DIR
    os.makedirs(output_dir, exist_ok=True)
    stamp = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
    chart_path = os.path.join(output_dir, f"{safe_name(title)}_{stamp}.png")
    fig.savefig(chart_path, dpi=150)
    plt.close(fig)
    return chart_path


def process_channel(
    channel_query,
    limit,
    create_chart_output=False,
    fast_mode=False,
    period_days=None,
):
    if limit < 0:
        raise RuntimeError("Meqdare limit nemitavanad manfi bashad.")
    effective_fast_mode = fast_mode and period_days is None
    channel_url = build_url(channel_query)
    data = extract_channel(channel_url, limit)

    title = data.get("channel") or data.get("uploader") or data.get("title") or "namoshakhas"
    channel_id = data.get("channel_id") or data.get("uploader_id") or "namoshakhas"
    channel_link = (
        data.get("channel_url") or data.get("uploader_url") or channel_url
        if not channel_url.startswith("ytsearch")
        else "namoshakhas"
    )

    print("\n================ Etelaate Kanal ================")
    print(f"Name kanal: {title}")
    print(f"Shenase kanal: {channel_id}")
    print(f"Link kanal: {channel_link}")
    if data.get("playlist_count") is not None:
        print(f"Tedad kolli playlist haye barrasi: {format_number(data.get('playlist_count'))}")

    subscriber_count = data.get("channel_follower_count")
    if subscriber_count is None:
        subscriber_count = data.get("uploader_follower_count")
    if subscriber_count is None:
        subscriber_count = get_subscriber_count(channel_link)
    print(f"Tedad subscriber: {format_number(subscriber_count)}")

    entries, shorts_error = collect_video_entries(
        data, channel_link, channel_url, limit
    )
    entries = [entry for entry in entries if entry]
    if not effective_fast_mode:
        enrich_entries(entries)
    all_entries_count = len(entries)
    undated_video_count = 0
    if period_days is not None:
        cutoff = datetime.datetime.now() - datetime.timedelta(days=period_days)
        undated_video_count = sum(get_entry_date(entry) is None for entry in entries)
        entries = [
            entry for entry in entries
            if (entry_date := get_entry_date(entry)) is not None
            and entry_date >= cutoff
        ]
    entries.sort(
        key=lambda entry: get_entry_date(entry) or datetime.datetime.min,
        reverse=True,
    )

    yearly = defaultdict(lambda: {"videos": 0, "views": 0})
    monthly = defaultdict(lambda: {"videos": 0, "views": 0})
    yearly_shorts = defaultdict(lambda: {"videos": 0, "views": 0})
    yearly_long = defaultdict(lambda: {"videos": 0, "views": 0})
    total_views = short_views = long_views = live_views = 0
    short_count = long_count = live_count = 0

    dated_entries = []
    views_by_entry = []

    for entry in entries:
        views = entry.get("view_count")
        if views is not None:
            views = int(views)
            total_views += views
            views_by_entry.append(views)

        date = get_entry_date(entry)
        if date:
            year = date.strftime("%Y")
            month = date.strftime("%Y-%m")
            dated_entries.append(date)
        else:
            year = "namoshakhas"
            month = "namoshakhas"

        yearly[year]["videos"] += 1
        monthly[month]["videos"] += 1
        if views is not None:
            yearly[year]["views"] += views
            monthly[month]["views"] += views

        if is_live(entry):
            live_count += 1
            live_views += views or 0
        elif is_short(entry):
            short_count += 1
            short_views += views or 0
            yearly_shorts[year]["videos"] += 1
            if views is not None:
                yearly_shorts[year]["views"] += views
        else:
            long_count += 1
            long_views += views or 0
            yearly_long[year]["videos"] += 1
            if views is not None:
                yearly_long[year]["views"] += views

    average_views = int(total_views / len(views_by_entry)) if views_by_entry else 0
    ranked = sorted(
        (entry for entry in entries if entry.get("view_count") is not None),
        key=lambda entry: int(entry["view_count"]),
        reverse=True,
    )
    top = ranked[:10]
    first_date = min(dated_entries) if dated_entries else None
    last_date = max(dated_entries) if dated_entries else None

    print(f"\nTedad video haye barrasi shode: {format_number(len(entries))}")
    print(f"Mojmoe bazdid haye video haye barrasi shode: {format_number(total_views)}")
    print(f"Miangin bazdid har video: {format_number(average_views)}")
    print(f"\nTedad short: {format_number(short_count)}")
    print(f"Mojmoe bazdid short ha: {format_number(short_views)}")
    print(f"Tedad video haye mamuli: {format_number(long_count)}")
    print(f"Mojmoe bazdid video haye mamuli: {format_number(long_views)}")
    print(f"Tedad live: {format_number(live_count)}")
    print(f"Mojmoe bazdid live ha: {format_number(live_views)}")
    if effective_fast_mode:
        print(
            "Tahlile sari faal ast: tarih, like va comment momkene kamel nabashad."
        )
    if shorts_error:
        print(f"Warning: shorts tab collect nashod: {shorts_error}")
    if first_date:
        print(f"Avalin enteshar: {first_date.strftime('%Y-%m-%d %H:%M')}")
    if last_date:
        print(f"Akharin enteshar: {last_date.strftime('%Y-%m-%d %H:%M')}")

    if yearly:
        print("\n================ Faaliate salane ================")
        for year in sorted(yearly, reverse=True):
            data_by_year = yearly[year]
            short_data = yearly_shorts.get(year, {"videos": 0, "views": 0})
            long_data = yearly_long.get(year, {"videos": 0, "views": 0})
            print(
                f"{year}: {format_number(data_by_year['videos'])} video, "
                f"{format_number(data_by_year['views'])} bazdid"
            )
            print(
                f"  Short: {format_number(short_data['videos'])} video, "
                f"{format_number(short_data['views'])} bazdid"
            )
            print(
                f"  Mamuli: {format_number(long_data['videos'])} video, "
                f"{format_number(long_data['views'])} bazdid"
            )

    if monthly:
        print("\n================ Faaliate mahiane ================")
        for month in sorted(monthly, reverse=True):
            if month != "namoshakhas":
                data_by_month = monthly[month]
                print(
                    f"{month}: {format_number(data_by_month['videos'])} video, "
                    f"{format_number(data_by_month['views'])} bazdid"
                )

    if top:
        print("\n================ 10 video poryabazdid ================")
        for index, entry in enumerate(top, start=1):
            date = get_entry_date(entry)
            date_text = date.strftime("%Y-%m-%d") if date else "namoshakhas"
            video_type = "LIVE" if is_live(entry) else ("SHORT" if is_short(entry) else "Mamuli")
            print(
                f"{index}. {entry.get('title') or 'namoshakhas'} "
                f"[{video_type}, {date_text}, {format_number(entry.get('view_count'))} bazdid]"
            )

    if views_by_entry:
        print(f"\nKamtarin bazdid: {format_number(min(views_by_entry))}")
        print(f"Bishtarin bazdid: {format_number(max(views_by_entry))}")

    print("\n================ Video haye taze ================")
    for entry in entries[:10]:
        date = get_entry_date(entry)
        date_text = date.strftime("%Y-%m-%d %H:%M") if date else "namoshakhas"
        video_type = "LIVE" if is_live(entry) else ("SHORT" if is_short(entry) else "Mamuli")
        duration_text = ""
        if entry.get("duration") is not None:
            try:
                seconds = int(entry["duration"])
                duration_text = f", {seconds // 60}:{seconds % 60:02d}"
            except (TypeError, ValueError):
                pass
        likes = entry.get("like_count")
        comments = entry.get("comment_count")
        print(
            f"- {entry.get('title') or 'namoshakhas'} "
            f"[{video_type}{duration_text}, {date_text}] "
            f"(Bazdid: {format_number(entry.get('view_count'))}, "
            f"Like: {format_number(likes)}, Comment: {format_number(comments)})"
        )

    summary = {
        "title": title,
        "channel_id": channel_id,
        "channel_link": channel_link,
        "channel_avatar": get_channel_avatar(data),
        "subscriber_count": subscriber_count,
        "analyzed_video_count": len(entries),
        "available_video_count": all_entries_count,
        "undated_video_count": undated_video_count,
        "period_days": period_days,
        "period_label": f"{period_days} روز اخیر" if period_days else "همهٔ زمان‌ها",
        "total_views": total_views,
        "average_views": average_views,
        "min_views": min(views_by_entry) if views_by_entry else 0,
        "max_views": max(views_by_entry) if views_by_entry else 0,
        "short_count": short_count,
        "short_views": short_views,
        "normal_count": long_count,
        "normal_views": long_views,
        "live_count": live_count,
        "live_views": live_views,
        "fast_analysis": effective_fast_mode,
        "shorts_warning": shorts_error,
        "first_publish": first_date.isoformat() if first_date else None,
        "last_publish": last_date.isoformat() if last_date else None,
        "yearly": dict(yearly),
        "monthly": dict(monthly),
        "videos": [
            {
                "title": entry.get("title") or "namoshakhas",
                "url": entry.get("webpage_url") or entry.get("url") or "",
                "view_count": entry.get("view_count"),
                "like_count": entry.get("like_count"),
                "comment_count": entry.get("comment_count"),
                "duration": entry.get("duration"),
                "type": "LIVE" if is_live(entry) else ("SHORT" if is_short(entry) else "Mamuli"),
                "publish_date": (
                    get_entry_date(entry).isoformat()
                    if get_entry_date(entry)
                    else None
                ),
            }
            for entry in entries
        ],
        "top_videos": [
            {
                "title": entry.get("title") or "namoshakhas",
                "url": entry.get("webpage_url") or entry.get("url") or "",
                "view_count": entry.get("view_count"),
                "like_count": entry.get("like_count"),
                "comment_count": entry.get("comment_count"),
                "duration": entry.get("duration"),
                "type": "LIVE" if is_live(entry) else ("SHORT" if is_short(entry) else "Mamuli"),
                "publish_date": (
                    get_entry_date(entry).isoformat()
                    if get_entry_date(entry)
                    else None
                ),
            }
            for entry in top
        ],
        "latest_videos": [
            {
                "title": entry.get("title") or "namoshakhas",
                "url": entry.get("webpage_url") or entry.get("url") or "",
                "view_count": entry.get("view_count"),
                "like_count": entry.get("like_count"),
                "comment_count": entry.get("comment_count"),
                "duration": entry.get("duration"),
                "type": "LIVE" if is_live(entry) else ("SHORT" if is_short(entry) else "Mamuli"),
                "publish_date": (
                    get_entry_date(entry).isoformat()
                    if get_entry_date(entry)
                    else None
                ),
            }
            for entry in entries[:10]
        ],
    }

    csv_path, json_path = save_results(
        title, channel_id, channel_link, subscriber_count, entries, summary
    )
    summary["csv_filename"] = os.path.basename(csv_path)
    summary["json_filename"] = os.path.basename(json_path)
    print(f"\nCSV zakhire shod: {csv_path}")
    print(f"JSON zakhire shod: {json_path}")

    if create_chart_output:
        chart_path = create_chart(title, monthly)
        if chart_path:
            print(f"Chart zakhire shod: {chart_path}")

    return summary


def main():
    parser = argparse.ArgumentParser(
        description="Namayeshe amare omomiye kanal YouTube bedune API"
    )
    parser.add_argument("channel", nargs="?", help="Name kanal, @handle ya link kanal")
    parser.add_argument(
        "--limit",
        type=int,
        default=50,
        help="Tedad video ha baraye namayesh va amargar (pishfarz: 50)",
    )
    parser.add_argument("--all", action="store_true", help="Hame vido ha ra barrasi kon")
    parser.add_argument("--chart", action="store_true", help="Nemo dare PNG mahiane besaz")
    parser.add_argument(
        "--fast",
        action="store_true",
        help="Tahlile sari bedune gereftane jozeyate tak-tak videoha",
    )
    args = parser.parse_args()

    current_query = args.channel
    limit = 0 if args.all else args.limit
    summaries = []

    def print_comparison():
        if len(summaries) < 2:
            return
        print("\n================ Moqayese kanal ha ================")
        print(
            f"{'Kanal':24} {'Subscriber':>14} {'Video':>8} "
            f"{'Total views':>16} {'Average':>16}"
        )
        for summary in summaries:
            print(
                f"{summary['title'][:24]:24} "
                f"{format_number(summary['subscriber_count']):>14} "
                f"{format_number(summary['analyzed_video_count']):>8} "
                f"{format_number(summary['total_views']):>16} "
                f"{format_number(summary['average_views']):>16}"
            )

    while True:
        try:
            if not current_query:
                current_query = input(
                    "\nName kanal, @handle ya link kanal ra vared konid: "
                ).strip()
            if not current_query:
                continue

            summary = process_channel(
                current_query, limit, args.chart, fast_mode=args.fast
            )
            summaries.append(summary)

        except (RuntimeError, yt_dlp.utils.DownloadError) as error:
            print(f"\nKhatta: {error}")
        except KeyboardInterrupt:
            print("\nBarname baste shod.")
            print_comparison()
            break

        current_query = None

        while True:
            try:
                choice = input(
                    "\n1 - Kanal jadid\n"
                    "0 - Baste shodan\n"
                    "Entekhab: "
                ).strip()
            except KeyboardInterrupt:
                print("\nBarname baste shod.")
                print_comparison()
                return
            except EOFError:
                print("\nBarname baste shod.")
                print_comparison()
                return

            if choice == "0":
                print("\nKhodafez!")
                print_comparison()
                return
            if choice == "1":
                break

            print("Lotfan 1 ya 0 ra vared konid.")


if __name__ == "__main__":
    main()
