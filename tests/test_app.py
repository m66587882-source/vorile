import contextlib
import datetime
import io
import os
import tempfile
import unittest
from unittest import mock

import app
import python2


class AnalyzerTests(unittest.TestCase):
    def test_build_url_preserves_at_handle(self):
        self.assertEqual(
            python2.build_url("@DiazMemer"),
            "https://www.youtube.com/@DiazMemer/videos",
        )

    def test_build_url_adds_videos_before_query_string(self):
        self.assertEqual(
            python2.build_url("https://www.youtube.com/@DiazMemer?feature=shared"),
            "https://www.youtube.com/@DiazMemer/videos",
        )

    def test_build_url_rejects_non_youtube_urls(self):
        for url in (
            "http://127.0.0.1:5000/",
            "https://youtube.com.example.org/@channel",
        ):
            with self.subTest(url=url), self.assertRaises(RuntimeError):
                python2.build_url(url)

    def test_output_dir_uses_temporary_storage_on_vercel(self):
        with (
            tempfile.TemporaryDirectory() as temp_dir,
            mock.patch.dict(os.environ, {"VERCEL": "1"}, clear=False),
            mock.patch.object(python2.tempfile, "gettempdir", return_value=temp_dir),
        ):
            self.assertEqual(
                python2.get_output_dir(),
                os.path.join(temp_dir, "output"),
            )

    def test_get_channel_avatar_prefers_uncropped_youtube_avatar(self):
        data = {
            "thumbnails": [
                {
                    "url": "https://yt3.ggpht.com/banner",
                    "width": 2048,
                    "height": 1152,
                },
                {
                    "url": "https://yt3.googleusercontent.com/avatar-small",
                    "width": 88,
                    "height": 88,
                },
                {
                    "url": "https://yt3.googleusercontent.com/avatar-full=s0",
                    "id": "avatar_uncropped",
                    "width": 48,
                    "height": 48,
                },
            ]
        }

        self.assertEqual(
            python2.get_channel_avatar(data),
            "https://yt3.googleusercontent.com/avatar-full=s0",
        )

    def test_get_channel_avatar_rejects_non_https_and_untrusted_hosts(self):
        data = {
            "thumbnails": [
                {"url": "http://yt3.googleusercontent.com/insecure"},
                {"url": "https://example.com/avatar"},
                {"url": "https://[invalid/avatar"},
            ]
        }

        self.assertIsNone(python2.get_channel_avatar(data))

    def test_collect_video_entries_merges_tabs_and_deduplicates(self):
        videos = {
            "entries": [
                {"id": "shared", "title": "Shared video"},
                {"id": "regular", "title": "Regular video"},
            ]
        }
        shorts = {
            "entries": [
                {"id": "shared", "title": "Shared short"},
                {"id": "short", "title": "Short video"},
            ]
        }

        with mock.patch.object(
            python2, "extract_channel", return_value=shorts
        ) as extract:
            entries, warning = python2.collect_video_entries(
                videos,
                "https://www.youtube.com/@sample",
                "https://www.youtube.com/@sample/videos",
                50,
            )

        self.assertEqual(extract.call_count, 1)
        self.assertIsNone(warning)
        self.assertEqual({entry["id"] for entry in entries}, {"shared", "regular", "short"})
        self.assertTrue(next(entry for entry in entries if entry["id"] == "shared")["is_short"])
        self.assertTrue(next(entry for entry in entries if entry["id"] == "short")["is_short"])
        self.assertNotIn("is_short", next(entry for entry in entries if entry["id"] == "regular"))

    def test_process_channel_filters_by_period(self):
        today = datetime.datetime.now()
        entries = [
            {
                "id": "recent",
                "title": "Recent short",
                "view_count": 120,
                "upload_date": (today - datetime.timedelta(days=5)).strftime("%Y%m%d"),
                "is_short": True,
            },
            {
                "id": "old",
                "title": "Old video",
                "view_count": 900,
                "upload_date": (today - datetime.timedelta(days=400)).strftime("%Y%m%d"),
            },
        ]
        channel_data = {
            "channel": "Sample",
            "channel_id": "UCsample",
            "channel_url": "https://www.youtube.com/@sample",
            "channel_follower_count": 42,
            "thumbnails": [{
                "url": "https://yt3.googleusercontent.com/sample-avatar",
                "id": "avatar_uncropped",
            }],
        }

        with (
            mock.patch.object(python2, "extract_channel", return_value=channel_data),
            mock.patch.object(python2, "collect_video_entries", return_value=(entries, None)),
            mock.patch.object(python2, "enrich_entries"),
            mock.patch.object(python2, "save_results", return_value=("report.csv", "report.json")),
            contextlib.redirect_stdout(io.StringIO()),
        ):
            summary = python2.process_channel("sample", 50, period_days=30)

        self.assertEqual(summary["analyzed_video_count"], 1)
        self.assertEqual(summary["available_video_count"], 2)
        self.assertEqual(summary["total_views"], 120)
        self.assertEqual(summary["short_count"], 1)
        self.assertEqual(summary["undated_video_count"], 0)
        self.assertEqual(
            summary["channel_avatar"],
            "https://yt3.googleusercontent.com/sample-avatar",
        )


class HistoryTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.db_path = os.path.join(self.temp_dir.name, "history.sqlite3")
        self.history_db_patch = mock.patch.object(app, "HISTORY_DB", self.db_path)
        self.history_db_patch.start()
        app.initialize_history()
        app.analysis_cache.clear()
        app.app.config["TESTING"] = True
        self.client = app.app.test_client()

    def tearDown(self):
        app.analysis_cache.clear()
        self.history_db_patch.stop()
        self.temp_dir.cleanup()

    def test_history_can_be_saved_read_and_deleted(self):
        summary = {
            "channel_id": "UCsample",
            "title": "Sample",
            "total_views": 1000,
            "short_views": 250,
            "normal_views": 750,
            "analyzed_video_count": 10,
        }
        app.save_history(summary)
        self.assertEqual(len(app.get_history("UCsample")), 1)

        deleted = app.delete_history("UCsample")

        self.assertEqual(deleted, 1)
        self.assertEqual(app.get_history("UCsample"), [])

    def test_delete_route_clears_history_and_cached_summary(self):
        summary = {
            "channel_id": "UCsample",
            "title": "Sample",
            "total_views": 1000,
            "short_views": 250,
            "normal_views": 750,
            "analyzed_video_count": 10,
        }
        app.save_history(summary)
        other_summary = {
            **summary,
            "channel_id": "UCother",
            "title": "Other",
        }
        app.save_history(other_summary)
        app.analysis_cache[("sample", 50, True, None)] = (0, summary)
        app.analysis_cache[("other", 50, True, None)] = (0, other_summary)

        response = self.client.post(
            "/history/UCsample/delete",
            follow_redirects=True,
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(app.get_history("UCsample"), [])
        self.assertEqual(len(app.get_history("UCother")), 1)
        self.assertEqual(list(app.analysis_cache), [("other", 50, True, None)])
        self.assertIn("تاریخچهٔ این کانال پاک شد.".encode("utf-8"), response.data)

    def test_delete_route_rejects_invalid_channel_id(self):
        response = self.client.post("/history/invalid%2Fchannel/delete")
        self.assertEqual(response.status_code, 404)

    def test_analysis_form_validates_without_calling_youtube(self):
        with mock.patch.object(app, "process_channel") as process:
            response = self.client.post(
                "/",
                data={"channel": "", "limit": "50", "period": "all"},
            )

        self.assertEqual(response.status_code, 200)
        process.assert_not_called()
        self.assertIn("لطفاً نام کانال یا لینک آن را وارد کنید.".encode("utf-8"), response.data)

    def test_analysis_results_show_channel_history_delete_form(self):
        summary = {
            "title": "Sample",
            "channel_id": "UCsample",
            "channel_link": "https://www.youtube.com/@sample",
            "channel_avatar": "https://yt3.googleusercontent.com/sample-avatar",
            "csv_filename": "sample.csv",
            "json_filename": "sample.json",
            "subscriber_count": 42,
            "total_views": 1000,
            "average_views": 100,
            "analyzed_video_count": 10,
            "short_count": 2,
            "short_views": 250,
            "live_count": 0,
            "normal_count": 8,
            "normal_views": 750,
            "max_views": 300,
            "history": [{
                "recorded_at": "2026-01-01 10:00:00",
                "subscriber_count": 42,
                "total_views": 1000,
                "short_views": 250,
                "normal_views": 750,
                "video_count": 10,
            }],
            "top_videos": [],
            "fast_analysis": True,
            "yearly": {},
        }

        with mock.patch.object(app, "get_cached_analysis", return_value=(summary, False)):
            response = self.client.post(
                "/",
                data={"channel": "sample", "limit": "50", "period": "all", "fast_mode": "on"},
            )

        self.assertEqual(response.status_code, 200)
        self.assertIn(b'action="/history/UCsample/delete"', response.data)
        self.assertIn("پاک‌کردن تاریخچهٔ این کانال".encode("utf-8"), response.data)
        self.assertIn(b"data-count=", response.data)
        self.assertIn(b'data-share-card', response.data)
        self.assertIn(b'data-channel-avatar="https://yt3.googleusercontent.com/sample-avatar"', response.data)
        self.assertIn(b'class="channel-avatar"', response.data)
        self.assertIn(b'class="share-avatar"', response.data)
        self.assertIn(b'class="share-download"', response.data)
        self.assertIn(b"renderShareCard", response.data)
        self.assertIn(b"canvas.toBlob", response.data)
        self.assertIn(b"prefers-reduced-motion: reduce", response.data)
        self.assertIn(b"@keyframes fall-in", response.data)
        self.assertIn(b"@keyframes directional-entry", response.data)
        self.assertIn(b'html[dir="rtl"] { --entry-x: 48px; --entry-over: -4px; }', response.data)
        self.assertIn(b'html[dir="ltr"] { --entry-x: -48px; --entry-over: 4px; }', response.data)
        self.assertIn(b'id="motion-toggle"', response.data)
        self.assertIn(b"youtubeAnalyzerMotionEnabled", response.data)
        self.assertIn(b"max-width: 760px", response.data)
        self.assertIn(b"@keyframes signal-ripple", response.data)
        self.assertIn(b"@keyframes card-scan", response.data)
        self.assertIn(b"@keyframes hero-entry", response.data)
        self.assertIn(b"@keyframes hero-light-sweep", response.data)
        self.assertIn(b"@keyframes hero-copy-arrive", response.data)
        self.assertIn(b"@keyframes page-intro-exit", response.data)
        self.assertIn(b"@keyframes intro-mark-arrive", response.data)
        self.assertIn(b'id="page-intro"', response.data)
        self.assertIn(b"pageIntro.classList.add(\"is-active\")", response.data)
        self.assertIn(b"@keyframes emblem-play-to-signal", response.data)
        self.assertIn(b"@keyframes emblem-signal-form", response.data)
        self.assertIn(b".hero.motion-in .brand-emblem", response.data)
        self.assertIn(b'class="brand-emblem"', response.data)
        self.assertIn(b'class="emblem-play"', response.data)
        self.assertIn(b'class="emblem-signal"', response.data)
        self.assertIn("سامانه آمادهٔ تحلیل".encode("utf-8"), response.data)
        self.assertIn(b'id="language-toggle"', response.data)
        self.assertIn(b"youtubeAnalyzerLanguage", response.data)
        self.assertIn(b"const transitionLanguage = async () =>", response.data)
        self.assertIn(b"pageContent.animate([", response.data)
        self.assertIn(b"duration: 460", response.data)
        self.assertIn(b"const entryDirection = currentLanguage === \"en\" ? -1 : 1;", response.data)
        self.assertIn(b'id="loading"', response.data)
        self.assertIn(b'class="loading-step is-active"', response.data)
        self.assertIn("اتصال به یوتیوب".encode("utf-8"), response.data)
        self.assertIn("بررسی فهرست ویدیوها".encode("utf-8"), response.data)
        self.assertIn("آماده‌سازی آمار و گزارش".encode("utf-8"), response.data)
        self.assertIn(b"updateLoadingStage(1), 1400", response.data)
        self.assertIn(b"updateLoadingStage(2), 4600", response.data)
        self.assertIn(b"aria-busy=\"true\"", response.data)
        self.assertIn(b"YouTube Channel Intelligence", response.data)
        self.assertIn(b"Channel comparison", response.data)
        self.assertIn(b"html[lang=\"en\"]", response.data)


if __name__ == "__main__":
    unittest.main()
