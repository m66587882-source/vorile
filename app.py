import os
import sqlite3
import threading
import time
import webbrowser
from collections import OrderedDict

from flask import (
    Flask,
    abort,
    flash,
    redirect,
    render_template,
    request,
    send_from_directory,
    url_for,
)
import yt_dlp

from python2 import process_channel


app = Flask(__name__)
app.config["SECRET_KEY"] = os.environ.get("SECRET_KEY") or os.urandom(32)
app.config["MAX_CONTENT_LENGTH"] = 16 * 1024
CACHE_TTL_SECONDS = 600
CACHE_MAX_ITEMS = 32
analysis_cache = OrderedDict()
cache_lock = threading.Lock()
OUTPUT_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "output")
HISTORY_DB = os.path.join(OUTPUT_DIR, "channel_history.sqlite3")


def initialize_history():
    os.makedirs(OUTPUT_DIR, exist_ok=True)
    connection = sqlite3.connect(HISTORY_DB)
    try:
        connection.execute(
            """
            CREATE TABLE IF NOT EXISTS channel_history (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                channel_id TEXT NOT NULL,
                title TEXT NOT NULL,
                recorded_at TEXT NOT NULL,
                subscriber_count INTEGER,
                total_views INTEGER NOT NULL,
                short_views INTEGER NOT NULL,
                normal_views INTEGER NOT NULL,
                video_count INTEGER NOT NULL
            )
            """
        )
        connection.execute(
            "CREATE INDEX IF NOT EXISTS idx_channel_history_channel_time "
            "ON channel_history(channel_id, recorded_at)"
        )
        connection.commit()
    finally:
        connection.close()


def save_history(summary):
    channel_id = summary.get("channel_id")
    if not channel_id or channel_id == "namoshakhas":
        return
    connection = sqlite3.connect(HISTORY_DB)
    try:
        connection.execute(
            """
            INSERT INTO channel_history (
                channel_id, title, recorded_at, subscriber_count, total_views,
                short_views, normal_views, video_count
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                channel_id,
                summary["title"],
                datetime_now_iso(),
                summary.get("subscriber_count"),
                summary["total_views"],
                summary["short_views"],
                summary["normal_views"],
                summary["analyzed_video_count"],
            ),
        )
        connection.commit()
    finally:
        connection.close()


def datetime_now_iso():
    return time.strftime("%Y-%m-%d %H:%M:%S")


def describe_channel_error(error):
    message = str(error)
    lowered = message.lower()
    if "sign in to confirm" in lowered or "not a bot" in lowered:
        return "یوتیوب موقتاً دسترسی به این کانال را محدود کرده است؛ کمی بعد دوباره تلاش کن."
    if "private" in lowered or "members-only" in lowered:
        return "این کانال یا بعضی از ویدیوهایش خصوصی هستند و قابل بررسی نیستند."
    if "http error 404" in lowered or "not found" in lowered:
        return "کانال یا لینک پیدا نشد؛ شناسه یا آدرس کانال را بررسی کن."
    if "timed out" in lowered or "connection" in lowered or "network" in lowered:
        return "اتصال به یوتیوب برقرار نشد؛ اینترنت را بررسی و دوباره تلاش کن."
    return f"دریافت اطلاعات ناموفق بود. جزئیات: {message.splitlines()[0][:240]}"


def get_history(channel_id, limit=12):
    if not channel_id or channel_id == "namoshakhas":
        return []
    connection = sqlite3.connect(HISTORY_DB)
    try:
        connection.row_factory = sqlite3.Row
        rows = connection.execute(
            """
            SELECT recorded_at, subscriber_count, total_views, short_views,
                   normal_views, video_count
            FROM channel_history
            WHERE channel_id = ?
            ORDER BY id DESC
            LIMIT ?
            """,
            (channel_id, limit),
        ).fetchall()
    finally:
        connection.close()
    return [dict(row) for row in reversed(rows)]


def delete_history(channel_id):
    connection = sqlite3.connect(HISTORY_DB)
    try:
        cursor = connection.execute(
            "DELETE FROM channel_history WHERE channel_id = ?",
            (channel_id,),
        )
        deleted_count = cursor.rowcount
        connection.commit()
    finally:
        connection.close()

    with cache_lock:
        cached_keys = [
            key
            for key, (_, summary) in analysis_cache.items()
            if summary.get("channel_id") == channel_id
        ]
        for key in cached_keys:
            del analysis_cache[key]
    return deleted_count


initialize_history()


def get_cached_analysis(channel, limit, fast_mode, period_days, force_refresh=False):
    key = (channel.strip().casefold(), limit, fast_mode, period_days)
    now = time.monotonic()
    if not force_refresh:
        with cache_lock:
            cached = analysis_cache.get(key)
            if cached and now - cached[0] < CACHE_TTL_SECONDS:
                analysis_cache.move_to_end(key)
                return cached[1].copy(), True
            if cached:
                del analysis_cache[key]

    summary = process_channel(
        channel, limit, False, fast_mode=fast_mode, period_days=period_days
    )
    if period_days is None:
        save_history(summary)
    summary["history"] = get_history(summary.get("channel_id"))
    with cache_lock:
        analysis_cache[key] = (time.monotonic(), summary)
        analysis_cache.move_to_end(key)
        while len(analysis_cache) > CACHE_MAX_ITEMS:
            analysis_cache.popitem(last=False)
    return summary.copy(), False


@app.route("/", methods=["GET", "POST"])
def index():
    summaries = []
    error = None
    channel_query = ""
    limit = 50
    fast_mode = True
    all_videos = False
    force_refresh = False
    cached_count = 0
    period = "all"
    period_days = None

    if request.method == "POST":
        channel_query = request.form.get("channel", "").strip()
        fast_mode = request.form.get("fast_mode") == "on"
        all_videos = request.form.get("all_videos") == "on"
        force_refresh = request.form.get("force_refresh") == "on"
        period = request.form.get("period", "all")
        try:
            period_options = {"all": None, "30": 30, "90": 90, "365": 365}
            if period not in period_options:
                error = "بازهٔ زمانی انتخاب‌شده معتبر نیست."
            else:
                period_days = period_options[period]
            raw_limit = request.form.get("limit", "50").strip()
            limit = 0 if all_videos else int(raw_limit)
            if not all_videos and not 1 <= limit <= 500:
                error = "تعداد ویدیو باید بین ۱ تا ۵۰۰ باشد."

            channels = [line.strip() for line in channel_query.splitlines() if line.strip()]
            if not channels:
                error = "لطفاً نام کانال یا لینک آن را وارد کنید."
            elif len(channels) > 5:
                error = "حداکثر ۵ کانال را می‌توانید هم‌زمان مقایسه کنید."

            if error is None:
                for channel in channels:
                    try:
                        effective_fast_mode = fast_mode and period_days is None
                        summary, was_cached = get_cached_analysis(
                            channel,
                            limit,
                            effective_fast_mode,
                            period_days,
                            force_refresh=force_refresh,
                        )
                        summary["source_query"] = channel
                        summary["from_cache"] = was_cached
                        summaries.append(summary)
                        cached_count += int(was_cached)
                    except (RuntimeError, yt_dlp.utils.DownloadError) as exc:
                        app.logger.warning("Channel analysis failed for %r: %s", channel, exc)
                        summaries.append({
                            "title": channel,
                            "error": describe_channel_error(exc),
                        })
        except ValueError:
            error = "تعداد ویدیو باید یک عدد بین ۱ تا ۵۰۰ باشد."
        except Exception:
            app.logger.exception("Unexpected error while analyzing channel")
            error = "خطای پیش‌بینی‌نشده رخ داد. جزئیات بیشتر در پنجره اجرای برنامه ثبت شده است."

    return render_template(
        "index.html",
        summaries=summaries,
        error=error,
        channel_query=channel_query,
        limit=limit or 50,
        fast_mode=fast_mode,
        all_videos=all_videos,
        force_refresh=force_refresh,
        cached_count=cached_count,
        period=period,
    )


@app.route("/download/<path:filename>")
def download_report(filename):
    if (
        os.path.basename(filename) != filename
        or filename in {".", ".."}
        or not filename.lower().endswith((".csv", ".json"))
    ):
        abort(404)
    return send_from_directory(OUTPUT_DIR, filename, as_attachment=True)


@app.route("/history/<channel_id>/delete", methods=["POST"])
def delete_channel_history(channel_id):
    if (
        not channel_id
        or len(channel_id) > 128
        or not channel_id.isascii()
        or not all(character.isalnum() or character in "_-" for character in channel_id)
    ):
        abort(404)
    deleted_count = delete_history(channel_id)
    if deleted_count:
        flash("تاریخچهٔ این کانال پاک شد.", "success")
    else:
        flash("برای این کانال تاریخچه‌ای پیدا نشد.", "info")
    return redirect(url_for("index"))


if __name__ == "__main__":
    threading.Timer(1, lambda: webbrowser.open("http://127.0.0.1:5000")).start()
    app.run(host="127.0.0.1", port=5000, debug=False)
