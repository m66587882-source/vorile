---
title: YouTube Channel Analyzer
emoji: "📺"
colorFrom: red
colorTo: purple
sdk: docker
app_port: 7860
pinned: false
---

# تحلیل‌گر کانال یوتیوب

برای اجرای محلی:

```powershell
python -m pip install -r requirements.txt
python app.py
```

آمار از اطلاعات عمومی یوتیوب با `yt-dlp` دریافت می‌شود و ممکن است کامل یا همیشه در دسترس نباشد. فایل‌های گزارش و تاریخچه در فضای دیسک موقت این Space ذخیره می‌شوند و با راه‌اندازی مجدد ممکن است پاک شوند.
