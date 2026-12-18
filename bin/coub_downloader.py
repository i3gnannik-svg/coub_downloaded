import os
import re
import requests
import subprocess
import time
import sys
import threading

# --- НАСТРОЙКИ КАЧЕСТВА (можно менять) ---
VIDEO_QUALITY = "higher"   # higher, high, med
AUDIO_QUALITY = "high"     # high, med
# -----------------------------------------

# --- НАСТРОЙКИ ОБЪЕДИНЕНИЯ ---
FFMPEG_STALL_TIMEOUT = 60   # сек: если ffmpeg не выдаёт прогресс дольше — считаем что завис
FFMPEG_MAX_TIME = 1800      # сек: абсолютный лимит на объединение (30 мин)
# -----------------------------------------

HEADERS = {
    'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36'
}

def clear_screen():
    os.system('cls' if os.name == 'nt' else 'clear')

def print_header():
    print("=" * 50)
    print("       COUB DOWNLOADER - с полной музыкой")
    print("=" * 50)
    print()

def get_coub_link():
    print("Введите ссылку на Coub:")
    print("Пример: https://coub.com/view/4aqg4q")
    print()
    link = input("👉 Ссылка: ").strip()
    if not link.startswith("http"):
        if "/view/" in link:
            link = "https://coub.com/" + link
        else:
            link = f"https://coub.com/view/{link}"
    return link

def download_file(url, filename, file_type="файл"):
    for attempt in range(3):
        try:
            print(f"📥 Скачиваю {file_type}: {filename} (попытка {attempt+1}/3)")
            response = requests.get(url, stream=True, headers=HEADERS, timeout=30)
            if response.status_code == 200:
                total_size = int(response.headers.get('content-length', 0))
                downloaded = 0
                with open(filename, 'wb') as f:
                    for chunk in response.iter_content(chunk_size=8192):
                        if chunk:
                            f.write(chunk)
                            downloaded += len(chunk)
                            if total_size > 0:
                                percent = (downloaded / total_size) * 100
                                print(f"   Прогресс: {percent:.1f}%", end='\r')
                print(f"\n   ✅ {file_type} скачан! ({downloaded / (1024*1024):.1f} MB)")
                return True
            else:
                print(f"   ❌ Ошибка HTTP {response.status_code}")
        except Exception as e:
            print(f"   ❌ Ошибка: {e}")
            if attempt < 2:
                print("   ⏳ Повтор через 2 секунды...")
                time.sleep(2)
    print(f"   ❌ Не удалось скачать {file_type}")
    return False

def get_coub_data(permalink):
    if "coub.com/view/" in permalink:
        permalink = permalink.split("/view/")[1].split("?")[0]
    api_url = f"https://coub.com/api/v2/coubs/{permalink}"
    print(f"🔍 Запрашиваю данные: {api_url}")
    for attempt in range(3):
        try:
            response = requests.get(api_url, headers=HEADERS, timeout=30)
            response.raise_for_status()
            print("   ✅ Данные получены!")
            return response.json()
        except requests.exceptions.Timeout:
            print(f"   ⏱️  Попытка {attempt+1}/3: Таймаут")
        except requests.exceptions.ConnectionError:
            print(f"   🔌 Попытка {attempt+1}/3: Ошибка соединения")
        except Exception as e:
            print(f"   ❌ Попытка {attempt+1}/3: {e}")
        if attempt < 2:
            print("   ⏳ Повтор через 2 секунды...")
            time.sleep(2)
    return None

def get_media_duration(filename):
    """Возвращает длительность медиафайла в секундах через ffprobe (или None)."""
    try:
        cmd = [
            'ffprobe', '-v', 'error',
            '-show_entries', 'format=duration',
            '-of', 'default=noprint_wrappers=1:nokey=1',
            filename
        ]
        result = subprocess.run(cmd, capture_output=True, text=True, timeout=30)
        if result.returncode == 0 and result.stdout.strip():
            return float(result.stdout.strip())
    except FileNotFoundError:
        return None
    except Exception:
        return None
    return None

def merge_files_with_progress(video_file, audio_file, output_file):
    """
    Объединяет видео и аудио с зацикливанием видео и показывает прогресс.
    Возвращает (success, message).
    """
    # Целевая длительность = длительность аудио (т.к. -shortest)
    target_duration = get_media_duration(audio_file)
    if target_duration is None:
        print("   ⚠️  Не удалось определить длительность аудио (ffprobe).")
        print("   ⚠️  Прогресс будет без процентов, но объединение продолжится.")

    cmd = [
        'ffmpeg',
        '-stream_loop', '-1',
        '-i', video_file,
        '-i', audio_file,
        '-shortest',
        '-map', '0:v:0',
        '-map', '1:a:0',
        '-y',
        output_file
    ]

    print(f"\n🔗 Объединяю: {os.path.basename(video_file)} + {os.path.basename(audio_file)}")
    if target_duration:
        print(f"   ⏱️  Целевая длительность: {target_duration:.1f} сек")
    print("   (прогресс обновляется в одной строке)")

    # Читаем stderr построчно, чтобы парсить time=...
    time_re = re.compile(r'time=(\d+):(\d+):(\d+(?:\.\d+)?)')
    last_progress_time = time.time()
    last_reported = -1
    proc = None

    try:
        proc = subprocess.Popen(
            cmd,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            text=True,
            bufsize=1
        )

        # Поток-сторож: убивает ffmpeg при зависании
        stalled = {'flag': False}
        start_time = time.time()

        def watchdog():
            while proc.poll() is None:
                now = time.time()
                if now - start_time > FFMPEG_MAX_TIME:
                    stalled['flag'] = True
                    print("\n   ⏰ Превышен общий лимит времени объединения. Прерываю ffmpeg...")
                    try:
                        proc.kill()
                    except Exception:
                        pass
                    return
                # last_progress_time обновляется из основного потока
                if now - last_progress_time > FFMPEG_STALL_TIMEOUT:
                    stalled['flag'] = True
                    print(f"\n   ⏰ ffmpeg не выдаёт прогресс более {FFMPEG_STALL_TIMEOUT} сек — похоже на зависание. Прерываю...")
                    try:
                        proc.kill()
                    except Exception:
                        pass
                    return
                time.sleep(1)

        wd = threading.Thread(target=watchdog, daemon=True)
        wd.start()

        # Читаем stderr
        for line in proc.stderr:
            last_progress_time = time.time()
            m = time_re.search(line)
            if m:
                h, mn, s = int(m.group(1)), int(m.group(2)), float(m.group(3))
                elapsed = h * 3600 + mn * 60 + s
                if target_duration and target_duration > 0:
                    percent = min(99.9, (elapsed / target_duration) * 100)
                    if abs(percent - last_reported) >= 0.5:
                        last_reported = percent
                        print(f"   🔄 Объединение: {percent:5.1f}%  ({elapsed:.1f}/{target_duration:.1f} сек)", end='\r')
                else:
                    # без цели — просто показываем прошедшее время
                    print(f"   🔄 Объединение: прошло {elapsed:.1f} сек", end='\r')

        proc.wait()
        print()  # переводим строку после \r

        if stalled['flag']:
            return False, "ffmpeg был прерван (таймаут/зависание)"

        if proc.returncode != 0:
            return False, f"ffmpeg завершился с кодом {proc.returncode}"

        # Проверка результата
        if not os.path.exists(output_file) or os.path.getsize(output_file) == 0:
            return False, "выходной файл не создан или пуст"

        print(f"   ✅ Объединение завершено: 100.0%")
        return True, "ok"

    except FileNotFoundError:
        return False, "ffmpeg не найден. Убедитесь, что ffmpeg.exe в PATH или в папке скрипта."
    except Exception as e:
        return False, f"ошибка запуска ffmpeg: {e}"
    finally:
        if proc is not None and proc.poll() is None:
            try:
                proc.kill()
            except Exception:
                pass

def main():
    clear_screen()
    print_header()

    coub_url = get_coub_link()
    print()
    print(f"📌 Обрабатываю: {coub_url}")
    print()

    coub_data = get_coub_data(coub_url)
    if not coub_data:
        print("\n❌ Не удалось получить данные после нескольких попыток.")
        print("   Проверьте:")
        print("   • Интернет-соединение")
        print("   • Правильность ссылки")
        print("   • Доступность сайта coub.com")
        input("\nНажмите Enter для выхода...")
        return

    title = coub_data.get('title', 'coub_video').replace(' ', '_')
    title = "".join(c for c in title if c.isalnum() or c in (' ', '_', '-')).rstrip()

    print(f"\n📝 Название: {title}")
    duration = coub_data.get('duration', 0)
    print(f"⏱️  Длительность видео: {duration} сек")

    video_versions = coub_data.get('file_versions', {}).get('html5', {}).get('video', {})
    audio_versions = coub_data.get('file_versions', {}).get('html5', {}).get('audio', {})

    if VIDEO_QUALITY in video_versions:
        video_url = video_versions[VIDEO_QUALITY]['url']
        print(f"🎬 Качество видео: {VIDEO_QUALITY}")
    elif 'high' in video_versions:
        video_url = video_versions['high']['url']
        print("🎬 Качество видео: high (higher недоступно)")
    else:
        video_url = list(video_versions.values())[0]['url']
        print("🎬 Качество видео: доступное по умолчанию")

    if AUDIO_QUALITY in audio_versions:
        audio_url = audio_versions[AUDIO_QUALITY]['url']
        print(f"🎵 Качество аудио: {AUDIO_QUALITY}")
    else:
        audio_url = list(audio_versions.values())[0]['url']
        print("🎵 Качество аудио: доступное по умолчанию")

    print()

    video_file = f"{title}_video.mp4"
    audio_file = f"{title}_audio.mp3"

    if not download_file(video_url, video_file, "видео"):
        print("\n❌ Скачивание видео не удалось")
        input("\nНажмите Enter для выхода...")
        return

    if not download_file(audio_url, audio_file, "аудио"):
        print("\n❌ Скачивание аудио не удалось")
        input("\nНажмите Enter для выхода...")
        return

    output_file = f"{title}_merged.mp4"

    success, msg = merge_files_with_progress(video_file, audio_file, output_file)

    if not success:
        print(f"\n❌ Ошибка при объединении: {msg}")
        print("\nВозможные причины:")
        print("   • ffmpeg отсутствует или не в PATH")
        print("   • Битый/неполный видео- или аудиофайл")
        print("   • Нехватка места на диске")
        print("   • Антивирус/система блокирует запуск ffmpeg")
        print("   Временные файлы оставлены — можно объединить вручную:")
        print(f"   ffmpeg -stream_loop -1 -i \"{video_file}\" -i \"{audio_file}\" -shortest -map 0:v:0 -map 1:a:0 -y \"{output_file}\"")
    else:
        print("\n" + "=" * 50)
        print("🎉 ГОТОВО! 🎉")
        print("=" * 50)
        print(f"📁 Файл: {output_file}")
        size_mb = os.path.getsize(output_file) / (1024*1024)
        print(f"💾 Размер: {size_mb:.2f} MB")
        print(f"📂 Папка: {os.path.abspath('.')}")
        print("=" * 50)

        cleanup = input("\n🗑️  Удалить временные файлы (видео и аудио)? (y/n): ").lower()
        if cleanup in ('y', 'д'):
            try:
                os.remove(video_file)
                os.remove(audio_file)
                print("✅ Временные файлы удалены")
            except Exception:
                print("⚠️ Не удалось удалить некоторые файлы")

    print()
    input("Нажмите Enter для выхода...")

if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        print("\n\n⚠️ Прервано пользователем")
        input("\nНажмите Enter для выхода...")
