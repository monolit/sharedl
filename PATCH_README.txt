ShareDL QuickJS-NG patch bundle
================================

Base repository:
  https://github.com/monolit/sharedl

Expected base commit:
  b508189d1d165df6224390f46896cb293cf98f75 (master, 2026-11-29)

Contents:
  apply_js_runtime_patch.py
      Applies guarded edits to the project files. It refuses to modify files
      when the expected source blocks do not match.

  scripts/build_quickjs_android.py
      Builds QuickJS-NG for Android from its pinned upstream commit and emits
      jniLibs/<abi>/libqjs.so.

  PATCH_NOTES_ANDROID_QUICKJS.md
      Implementation notes and limitations.

How to apply:
  1. Clone/update monolit/sharedl to the expected base commit.
  2. Extract this ZIP into the repository root (merge the scripts/ folder).
  3. Run: python apply_js_runtime_patch.py
  4. Build: gradle :app:assembleDebug --no-daemon

The APK build downloads the pinned QuickJS-NG source and uses Android NDK
27.2.12479018 plus CMake. The CI workflow is updated by the patch to install
these SDK components.

Important:
  QuickJS-NG is an official runtime supported by yt-dlp. yt-dlp also needs its
  EJS challenge-solver scripts; this patch installs yt-dlp-ejs. JavaScript
  solving is separate from YouTube GVS PO Token enforcement, so an HTTP 403
  caused by missing PO Tokens may still need a separate provider.
