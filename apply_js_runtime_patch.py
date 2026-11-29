#!/usr/bin/env python3
"""Apply the ShareDL Android QuickJS-NG / yt-dlp-EJS integration.

Run from the root of a clean monolit/sharedl checkout:
    python apply_js_runtime_patch.py
"""
from __future__ import annotations

from pathlib import Path
import textwrap

ROOT = Path.cwd()


def replace_once(path: str, old: str, new: str) -> None:
    target = ROOT / path
    if not target.is_file():
        raise FileNotFoundError(f"Expected repository file: {path}")
    current = target.read_text(encoding="utf-8")
    if new in current:
        print(f"already patched: {path}")
        return
    count = current.count(old)
    if count != 1:
        raise RuntimeError(
            f"{path}: expected exactly one matching source block, found {count}. "
            "The repository has changed; do not apply this patch blindly."
        )
    target.write_text(current.replace(old, new, 1), encoding="utf-8")
    print(f"patched: {path}")


# --- Python downloader: include matching EJS package and register bundled qjs. ---
replace_once(
    "app/src/main/python/dl.py",
    '"""Загрузчик для ShareDL: yt-dlp -> gallery-dl -> og:image.\n'
    'Вызывается из Kotlin через Chaquopy. Обновления yt-dlp/gallery-dl берутся из PyPI\n'
    'как wheel и подключаются через sys.path (без пересборки APK)."""',
    '"""Загрузчик для ShareDL: yt-dlp -> gallery-dl -> og:image.\n'
    'Вызывается из Kotlin через Chaquopy. Обновления yt-dlp/gallery-dl/yt-dlp-ejs\n'
    'берутся из PyPI как wheel и подключаются через sys.path (без пересборки APK)."""'
)
replace_once(
    "app/src/main/python/dl.py",
    'PKGS = {"yt-dlp": "yt_dlp", "gallery-dl": "gallery_dl"}',
    'PKGS = {"yt-dlp": "yt_dlp", "gallery-dl": "gallery_dl", "yt-dlp-ejs": "yt_dlp_ejs"}'
)
replace_once(
    "app/src/main/python/dl.py",
    '# Remove an updater wheel left by older builds. The app no longer installs or\n'
    '# loads yt-dlp-ejs; yt-dlp keeps its own default JS-runtime configuration.\n'
    'for _obsolete_wheel in glob.glob(os.path.join(UPD, "yt_dlp_ejs-*.whl")):\n'
    '    try:\n'
    '        os.remove(_obsolete_wheel)\n'
    '    except OSError:\n'
    '        pass\n\n',
    ''
)
replace_once(
    "app/src/main/python/dl.py",
    '    args += filtered_extra\n'
    '    # Do not let custom arguments reactivate downloadable EJS components.\n'
    '    args += ["--no-remote-components"]',
    '    args += filtered_extra\n'
    '    # Android bundles QuickJS-NG as an executable in nativeLibraryDir. Keep\n'
    '    # yt-dlp\'s default Deno preference, with this explicit QuickJS fallback.\n'
    '    # The companion yt-dlp-ejs package supplies the local challenge scripts;\n'
    '    # remote component downloads remain disabled for predictable offline use.\n'
    '    js_runtime = o.get("js_runtime")\n'
    '    if js_runtime and os.path.isfile(js_runtime) and os.access(js_runtime, os.X_OK):\n'
    '        args += ["--js-runtimes", f"quickjs:{js_runtime}"]\n'
    '    args += ["--no-remote-components"]'
)

# --- Kotlin: pass the extracted native executable path to Python. ---
replace_once(
    "app/src/main/java/app/sharedl/Downloader.kt",
    '            .put("tmp", ctx.cacheDir.absolutePath)\n'
    '            .put("proxy", Prefs.proxy(ctx).trim())',
    '            .put("tmp", ctx.cacheDir.absolutePath)\n'
    '            .put("js_runtime", File(ctx.applicationInfo.nativeLibraryDir, "libqjs.so").absolutePath)\n'
    '            .put("proxy", Prefs.proxy(ctx).trim())'
)

# --- Gradle: build and package qjs in the APK's extracted native-library directory. ---
replace_once(
    "app/build.gradle.kts",
    'val includeX86_64 = providers.gradleProperty("sharedl.includeX86_64")\n'
    '    .map { it.toBoolean() }\n'
    '    .getOrElse(false)\n',
    'val includeX86_64 = providers.gradleProperty("sharedl.includeX86_64")\n'
    '    .map { it.toBoolean() }\n'
    '    .getOrElse(false)\n'
    '\n'
    '// QuickJS-NG is built as an Android executable and packaged under jniLibs.\n'
    'val quickJsJniLibs = layout.buildDirectory.dir("generated/quickjs/jniLibs")\n'
    'val quickJsAbis = if (includeX86_64) "arm64-v8a,x86_64" else "arm64-v8a"\n'
)
replace_once(
    "app/build.gradle.kts",
    'android {\n'
    '    namespace = "app.sharedl"\n'
    '    compileSdk = 34\n',
    'android {\n'
    '    namespace = "app.sharedl"\n'
    '    compileSdk = 34\n'
    '    ndkVersion = "27.2.12479018"\n'
)
replace_once(
    "app/build.gradle.kts",
    '    // нужно, чтобы libffmpeg.so лежал распакованным в nativeLibraryDir\n'
    '    packaging { jniLibs { useLegacyPackaging = true } }\n',
    '    // libffmpeg.so and the qjs executable must be extracted into nativeLibraryDir.\n'
    '    // Keep qjs intact: it is an executable ELF stored with a .so filename so\n'
    '    // Android extracts it to the permitted native-library directory.\n'
    '    packaging {\n'
    '        jniLibs {\n'
    '            useLegacyPackaging = true\n'
    '            keepDebugSymbols += setOf("**/libqjs.so")\n'
    '        }\n'
    '    }\n'
    '    sourceSets.getByName("main").jniLibs.srcDir(quickJsJniLibs)\n'
)
replace_once(
    "app/build.gradle.kts",
    '}\n\n'
    'chaquopy {\n',
    '}\n\n'
    'val buildQuickJs = tasks.register<Exec>("buildQuickJs") {\n'
    '    val buildScript = rootProject.file("scripts/build_quickjs_android.py")\n'
    '    inputs.file(buildScript)\n'
    '    inputs.property("quickJsAbis", quickJsAbis)\n'
    '    outputs.dir(quickJsJniLibs)\n'
    '    commandLine(\n'
    '        "python3",\n'
    '        buildScript.absolutePath,\n'
    '        quickJsJniLibs.get().asFile.absolutePath,\n'
    '        "--ndk", android.ndkDirectory.absolutePath,\n'
    '        "--abis", quickJsAbis\n'
    '    )\n'
    '}\n\n'
    'tasks.configureEach {\n'
    '    if (name == "preBuild") dependsOn(buildQuickJs)\n'
    '}\n\n'
    'chaquopy {\n'
)
replace_once(
    "app/build.gradle.kts",
    '            install("yt-dlp")\n'
    '            install("gallery-dl")',
    '            install("yt-dlp")\n'
    '            // EJS challenge scripts must accompany the installed yt-dlp version.\n'
    '            install("yt-dlp-ejs==0.8.0")\n'
    '            install("gallery-dl")'
)

# --- CI: install the pinned NDK and CMake needed to build QuickJS-NG. ---
replace_once(
    ".github/workflows/build.yml",
    '      # gradlew в проекте нет — ставим Gradle 8.7 (нужен для AGP 8.5.2)\n',
    '      - name: Install Android NDK and CMake for QuickJS-NG\n'
    '        run: "$ANDROID_HOME/cmdline-tools/latest/bin/sdkmanager \\"ndk;27.2.12479018\\" \\"cmake;3.22.1\\""\n'
    '\n'
    '      # gradlew в проекте нет — ставим Gradle 8.7 (нужен для AGP 8.5.2)\n'
)

# --- README: explain runtime vs EJS and the remaining PO Token limitation. ---
replace_once(
    "README.md",
    'ShareDL не устанавливает `yt-dlp-ejs` и не использует Android WebView как JS challenge provider.\n'
    'Для JavaScript yt-dlp оставлен штатный выбор runtime (по умолчанию Deno, если он доступен в `PATH`);\n'
    'удалённые EJS-компоненты отключены. Сам runtime и challenge-solver — разные части: без EJS-скриптов\n'
    'YouTube может не отдать некоторые потоки, даже если JavaScript runtime доступен. APK не включает\n'
    'Deno для Android. WebView в разделе Cookies остаётся только для обычного входа на сайты и сохранения cookies.',
    'ShareDL включает QuickJS-NG `0.18.0`, собираемый под Android NDK для `arm64-v8a` '
    '(и `x86_64` при отдельной dev-сборке). Исполняемый файл упакован как '
    '`libqjs.so` в `jniLibs`, чтобы Android извлекал его в `nativeLibraryDir`: запуск '
    'бинарников из обычной writable-папки приложения на современных Android блокируется.\n\n'
    'yt-dlp получает `--js-runtimes quickjs:<nativeLibraryDir>/libqjs.so`. Штатный runtime '
    'Deno остаётся первым по приоритету, но в APK не поставляется; QuickJS-NG используется '
    'как доступный локальный fallback. Вместе с yt-dlp устанавливается `yt-dlp-ejs` '
    '`0.8.0` — набор challenge-solver скриптов. При обновлении приложения пакет EJS '
    'также обновляется из PyPI.\n\n'
    'Это включает решение JavaScript signature / `n` challenges, но не гарантирует '
    'скачивание каждого YouTube-потока: GVS PO Token, ограничения IP/аккаунта и ответы '
    'HTTP 403 являются отдельными механизмами и могут требовать PO Token Provider, cookies '
    'или другой сети. WebView в разделе Cookies по-прежнему используется только для входа '
    'на сайты и сохранения cookies.'
)

# New build script and patch notes are included alongside this apply script.
new_files = {
    "scripts/build_quickjs_android.py": ROOT / "scripts" / "build_quickjs_android.py",
    "PATCH_NOTES_ANDROID_QUICKJS.md": ROOT / "PATCH_NOTES_ANDROID_QUICKJS.md",
}
for relative, source in new_files.items():
    packaged = Path(__file__).parent / relative
    if not packaged.is_file():
        raise FileNotFoundError(f"Patch bundle is missing {relative}")
    destination = ROOT / relative
    destination.parent.mkdir(parents=True, exist_ok=True)
    if destination.exists():
        if destination.read_bytes() == packaged.read_bytes():
            print(f"already present: {relative}")
            continue
        raise FileExistsError(f"Refusing to overwrite a different existing file: {relative}")
    destination.write_bytes(packaged.read_bytes())
    print(f"added: {relative}")

print("\nQuickJS-NG / yt-dlp-EJS integration applied.")
print("Next: gradle :app:assembleDebug --no-daemon")
