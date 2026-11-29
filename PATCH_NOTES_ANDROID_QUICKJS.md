# ShareDL — Android QuickJS-NG runtime

- Bundle QuickJS-NG `0.18.0` as an Android executable for `arm64-v8a`; optional `x86_64` build remains available for emulator builds.
- Package the executable as `libqjs.so` in `jniLibs`, so Android extracts it into `ApplicationInfo.nativeLibraryDir`. This avoids trying to execute a binary from the app's writable data directory, which modern Android disallows.
- Pass the bundled binary to yt-dlp with `--js-runtimes quickjs:/.../libqjs.so`.
- Install the matching local EJS challenge-solver package (`yt-dlp-ejs==0.8.0`) and include it in the app's PyPI wheel updater.
- Keep remote EJS component downloads disabled. The local EJS package is used instead.
- Build QuickJS-NG from pinned upstream commit `d7215b0ad3fc2c562e8317fd9bca058fd4863804` using Android NDK `27.2.12479018`.
- Note: JavaScript challenge solving does not itself generate GVS PO Tokens. Some YouTube formats may still return HTTP 403 and may require a separate PO Token provider, cookies, or a different network.

## Build

```bash
python apply_js_runtime_patch.py
gradle :app:assembleDebug --no-daemon
```

For the optional x86_64 emulator build:

```bash
gradle :app:assembleDebug -Psharedl.includeX86_64=true --no-daemon
```
