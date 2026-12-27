@echo off
chcp 65001 >nul
cd /d E:\SD_OpenVINO\ArtForge
echo [%date% %time%] 小说更新开始 >> output\podcast\novel_update.log
python scripts\novel_podcast_daily.py --words 1500 >> output\podcast\novel_update.log 2>&1
if errorlevel 1 (
  echo [%date% %time%] 写章/朗读失败,跳过上传 >> output\podcast\novel_update.log
  exit /b 1
)
python scripts\podcast_publish_wechat.py >> output\podcast\novel_update.log 2>&1
echo [%date% %time%] 完成,草稿已推送,需后台插入音频发布 >> output\podcast\novel_update.log
