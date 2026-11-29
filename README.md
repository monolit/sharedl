# ShareDL

Android: поделитесь ссылкой — файл скачается сразу (yt-dlp + gallery-dl на Chaquopy, ffmpeg из youtubedl-android).

## Сборка
Android Studio → Open → Run, либо GitHub Actions (`.github/workflows/build.yml`).
На машине сборки нужен Python 3.13 (как в `app/build.gradle.kts`).

По умолчанию собирается `arm64-v8a` с `curl-cffi 0.17.0`: перед установкой Gradle
готовит Android-wheel с CFFI requirement, совместимым с CPython 3.13 / Chaquopy
(для CPython 3.15 upstream требует CFFI 2.1.1 из-за изменения ABI). При Cloudflare/403 yt-dlp
один раз повторяет запрос с отпечатком Chrome 131 Android. Для сборки с `x86_64`
(эмулятор; без `curl-cffi` и автоматического impersonation) передайте Gradle-свойство:

```bash
gradle :app:assembleDebug -Psharedl.includeX86_64=true
```

Impersonation меняет TLS/HTTP2 fingerprint, но не исполняет JavaScript challenge Cloudflare.
Если сайт продолжает отдавать 403, может потребоваться активная браузерная сессия/cookies
или другая сеть/IP.

## Подпись релиза через GitHub Secrets
```bash
keytool -genkeypair -v -keystore release.jks -alias sharedl -keyalg RSA -keysize 2048 -validity 10000
base64 -w0 release.jks     # результат → секрет KEYSTORE_BASE64
```
Секреты репозитория: `KEYSTORE_BASE64`, `KEYSTORE_PASSWORD`, `KEY_ALIAS`, `KEY_PASSWORD`.
Без секретов release собирается отладочным ключом. Храните release.jks в надёжном месте:
обновления можно ставить только поверх APK, подписанного тем же ключом.

## Переводы
Источник — `tools/gen_strings.py` (en, ru, uz, kk, tg, be). Запуск: `python3 tools/gen_strings.py`.
Для совместной работы можно подключить Weblate или Crowdin к `app/src/main/res/values*/strings.xml`.
Узбекский, казахский, таджикский и белорусский переводы стоит вычитать носителям.

## libdl
`app/src/main/python/libdl.py` — копия github.com/monolit/libdl (MIT), включается переключателем «libdl (экспериментально)».

## JavaScript в yt-dlp

ShareDL включает QuickJS-NG `0.18.0`, собираемый под Android NDK для `arm64-v8a` (и `x86_64` при отдельной dev-сборке). Исполняемый файл упакован как `libqjs.so` в `jniLibs`, чтобы Android извлекал его в `nativeLibraryDir`: запуск бинарников из обычной writable-папки приложения на современных Android блокируется.

yt-dlp получает `--js-runtimes quickjs:<nativeLibraryDir>/libqjs.so`. Штатный runtime Deno остаётся первым по приоритету, но в APK не поставляется; QuickJS-NG используется как доступный локальный fallback. Вместе с yt-dlp устанавливается `yt-dlp-ejs` `0.8.0` — набор challenge-solver скриптов. При обновлении приложения пакет EJS также обновляется из PyPI.

Это включает решение JavaScript signature / `n` challenges, но не гарантирует скачивание каждого YouTube-потока: GVS PO Token, ограничения IP/аккаунта и ответы HTTP 403 являются отдельными механизмами и могут требовать PO Token Provider, cookies или другой сети. WebView в разделе Cookies по-прежнему используется только для входа на сайты и сохранения cookies.
