# macOS native mGBA notes (community, unsupported)

These are field notes from one private installation, not a support claim. The documented and
tested boundary stays the [Ubuntu 24.04 amd64 setup](native-install.md). Nothing here changes
Pokegent code, contracts or defaults.

## Observed boundary

| Host | Architecture | Python | mGBA binding | Evidence |
|---|---|---|---|---|
| macOS 27.2 (Apple silicon) | arm64 | CPython 3.11.18 (uv) | 0.10.5, built from source | Several days of `pokegent` supervisor segments with RAM-verified System One moves, restart from published saves |
| macOS 13.2.1 (Intel Core i5) | x86_64 | CPython 3.11.15 (uv) | 0.10.5, built from source | The same save resumed after a move between machines; RAM-verified moves, stream `/ws/frames` at 60 frames/s |

Neither host ran the full public check suite for this note. The ROM was the user's own
FireRed (USA) 1.0, verified by SHA-1 against the ROM profiles, and the local data were
created with `pokegent rom-data setup` as documented.

## Why a source build

The PyPI `mgba==0.10.2` macOS wheels are x86_64 only, and no package ships the native library
the binding loads. The notarized mGBA app is a GUI, not the Python binding. Both hosts built
the official mGBA 0.10.5 release source with its Python binding:

- Archive: `https://github.com/mgba-emu/mgba/archive/0.10.5.tar.gz`, linked as the source
  download on the [mGBA downloads page](https://mgba.io/downloads.html) for the
  [0.10.5 release](https://mgba.io/2025/03/08/mgba-0.10.5/).
- SHA-256 of the archive as downloaded on 2026-12-08:
  `91d6fbd32abcbdf030d58d3f562de25ebbc9d56040d513ff8e5c19bee9dacf14`. GitHub generates these
  archives; verify the hash before building and treat a mismatch as a stop.
- The source trees on both hosts were identical to this archive except for the local patch below.

## Build outline

Use a project-only CPython 3.11 environment and CMake 3.x (3.31 worked; the project is a legacy
CMake layout). Build only the library and the Python binding:

```sh
PY=/path/to/venv/bin/python
INC=$("$PY" -c 'import sysconfig; print(sysconfig.get_paths()["include"])')
LIB=$("$PY" -c 'import os, sysconfig as s; print(os.path.join(s.get_config_var("LIBDIR"), s.get_config_var("LDLIBRARY")))')
test -f "$LIB" || echo "no shared libpython for this interpreter: stop" >&2
cmake ../mgba-0.10.5 -DCMAKE_BUILD_TYPE=Release -DCMAKE_OSX_ARCHITECTURES="$(uname -m)" \
  -DBUILD_PYTHON=ON -DBUILD_SHARED=ON -DBUILD_STATIC=OFF -DBUILD_QT=OFF -DBUILD_SDL=OFF \
  -DBUILD_GL=OFF -DBUILD_GLES2=OFF -DBUILD_GLES3=OFF -DUSE_EPOXY=OFF -DUSE_FFMPEG=OFF \
  -DUSE_LUA=OFF -DUSE_SQLITE3=OFF -DUSE_LIBZIP=OFF -DUSE_MINIZIP=OFF -DUSE_ELF=OFF \
  -DUSE_GDB_STUB=OFF -DUSE_DISCORD_RPC=OFF -DUSE_PNG=OFF \
  -DPYTHON_EXECUTABLE="$PY" -DPYTHON_INCLUDE_DIR="$INC" -DPYTHON_LIBRARY="$LIB"
make -j2 mgba-py-bdist
```

Then install the produced wheel (`src/platform/python/dist/mgba-0.10.5-*.whl`) with `--no-deps`
into the same environment, and run the process with `DYLD_LIBRARY_PATH` set to the build
directory only.

Pitfalls seen on both hosts:

- **Wrong Python linked.** Without `PYTHON_INCLUDE_DIR` and `PYTHON_LIBRARY` from the exact
  environment's `sysconfig`, CMake can link another Python (for example Homebrew's) while it runs
  the intended interpreter. The import then fails or crashes. Both hosts used uv-managed CPython
  builds, whose `LDLIBRARY` is the single shared `libpython3.11.dylib` in `LIBDIR`; the command
  above selects exactly that file instead of globbing.
- **Invalid wheel version from a release archive.** A release archive has no Git metadata
  (`GIT_REV=-1`), and the binding's `setup.py` then produces `0.10.5.-1+g(unknown)`, which
  setuptools rejects. A private one-line guard that skips the Git suffix when `GIT_REV` is `-1`
  fixed it. This is a local packaging workaround, not an mGBA or Pokegent change.
- **Missing e-reader symbol at import.** With FFmpeg off, the CFFI header parse still declares the
  FFmpeg-backed e-reader scanner, and import fails on `EReaderAnchorListAppend`. Guarding those
  declarations in `include/mgba/gba/interface.h` and `include/mgba/internal/gba/cart/ereader.h`
  with `#if defined(USE_FFMPEG) || !defined(PYCPARSE)` fixed it. Do not stub the functions.
- **Bundled libpng and newer SDKs.** Per architecture:
  - arm64: the bundled libpng failed on the removed `fp.h`. The build used Homebrew's libpng
    instead (`USE_PNG=ON`, `PNG_LIBRARY=/opt/homebrew/opt/libpng/lib/libpng16.dylib`,
    `PNG_PNG_INCLUDE_DIR=/opt/homebrew/opt/libpng/include`) with the system zlib.
  - x86_64: `-DUSE_PNG=OFF`, as in the command above.

  Pokegent's stream did not need mGBA's PNG support in either setup.
- **Loader diagnosis.** For import errors, compare `otool -L` and `nm -gu` of the binding with
  `nm -gU` of the dylib instead of widening `DYLD_LIBRARY_PATH`.

## Local patch (reference)

The complete difference between the archive above and the built tree. The `setup.py` hunk fixes
the wheel version; the two header hunks keep the FFmpeg-only e-reader scanner out of the CFFI
parse; the `_builder.h` hunk only changes a comment so that CFFI regenerates its module. It is a
private build workaround, not a proposed mGBA change.

```diff
--- a/src/platform/python/setup.py
+++ b/src/platform/python/setup.py
@@ -11,7 +11,9 @@


 version = '{}.{}.{}'.format(*(get_version_component(p) for p in ('LIB_VERSION_MAJOR', 'LIB_VERSION_MINOR', 'LIB_VERSION_PATCH')))
-if not get_version_component('GIT_TAG'):
+# A verified release archive has no .git metadata (GIT_REV=-1).
+# Use its declared release version rather than emitting the invalid -1+g(unknown).
+if not get_version_component('GIT_TAG') and get_version_component('GIT_REV') != '-1':
     version += '.{}+g{}'.format(*(get_version_component(p) for p in ('GIT_REV', 'GIT_COMMIT_SHORT')))

 setup(
--- a/include/mgba/gba/interface.h
+++ b/include/mgba/gba/interface.h
@@ -101,6 +101,7 @@
 void GBACartEReaderQueueCard(struct GBA* gba, const void* data, size_t size);

 struct EReaderScan;
+#if defined(USE_FFMPEG) || !defined(PYCPARSE)
 #ifdef USE_PNG
 MGBA_EXPORT struct EReaderScan* EReaderScanLoadImagePNG(const char* filename);
 #endif
@@ -112,6 +113,7 @@
 MGBA_EXPORT bool EReaderScanCard(struct EReaderScan*);
 MGBA_EXPORT void EReaderScanOutputBitmap(const struct EReaderScan*, void* output, size_t stride);
 MGBA_EXPORT bool EReaderScanSaveRaw(const struct EReaderScan*, const char* filename, bool strict);
+#endif

 CXX_GUARD_END

--- a/include/mgba/internal/gba/cart/ereader.h
+++ b/include/mgba/internal/gba/cart/ereader.h
@@ -79,6 +79,8 @@
 	struct EReaderCard cards[EREADER_CARDS_MAX];
 };

+// Match the optional scanner implementation in cart/ereader.c for CFFI.
+#if defined(USE_FFMPEG) || !defined(PYCPARSE)
 struct EReaderAnchor;
 struct EReaderBlock;
 DECLARE_VECTOR(EReaderAnchorList, struct EReaderAnchor);
@@ -103,6 +105,7 @@
 	struct EReaderAnchorList anchors;
 	struct EReaderBlockList blocks;
 };
+#endif

 void GBACartEReaderInit(struct GBACartEReader* ereader);
 void GBACartEReaderDeinit(struct GBACartEReader* ereader);
@@ -112,6 +115,7 @@
 uint8_t GBACartEReaderReadFlash(struct GBACartEReader* ereader, uint32_t address);
 void GBACartEReaderScan(struct GBACartEReader* ereader, const void* data, size_t size);

+#if defined(USE_FFMPEG) || !defined(PYCPARSE)
 struct EReaderScan* EReaderScanCreate(unsigned width, unsigned height);
 void EReaderScanDetectParams(struct EReaderScan*);
 void EReaderScanDetectAnchors(struct EReaderScan*);
@@ -121,6 +125,7 @@
 void EReaderScanDetectBlockThreshold(struct EReaderScan*, int block);
 bool EReaderScanRecalibrateBlock(struct EReaderScan*, int block);
 bool EReaderScanScanBlock(struct EReaderScan*, int block, bool strict);
+#endif

 CXX_GUARD_END

--- a/src/platform/python/_builder.h
+++ b/src/platform/python/_builder.h
@@ -21,6 +21,7 @@
 #define CXX_GUARD_START
 #define CXX_GUARD_END

+/* Expose only symbols provided by the configured native features. */
 #define PYCPARSE
 #define va_list void*

```

## Not covered

No claim for other macOS versions, for Rosetta, for 24/7 operation or for any release gate. The
loopback-only rules for the stream, dashboard and agent ports apply unchanged.
