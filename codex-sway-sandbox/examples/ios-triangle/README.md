# ios-triangle — C + GLES3 app targeting both Linux and iOS

Proof-of-concept for writing an iOS app in plain C on this Linux sandbox:
one codebase, tested natively on the sway display, cross-compiled for
arm64-apple-ios with stock LLVM.

## Layout

| file | role |
|---|---|
| `renderer.h` / `triangle.c` | the app proper — pure OpenGL ES 3.0, **zero platform calls**; compiles unchanged for Linux (mesa, `<GLES3/gl3.h>`) and iOS (`<OpenGLES/ES3/gl.h>`) |
| `main_sdl.c` | SDL3 platform layer (window, GL ES context, input loop). SDL also supports iOS, where it provides the UIKit lifecycle — so this file is the eventual iOS entry point too |
| `main_ios.m` | minimal native UIKit/EAGL shell for the first physical-device proof; taps cycle the same renderer palette |
| `Info.plist.in` / `build-ipa.sh` | builds and packages a real unsigned `Payload/Triangle.app` IPA, ready for free signing in iLoader |
| `Makefile` | native Linux build (`make triangle`) |
| `triangle-flow.json` | re-runnable `ui run` flow: launch, assert rendered pixels, cycle state via keyboard + pointer, quit |
| `check-pixels.py` | screenshots the window with `grim` and asserts actual rendered colours (background + triangle centroid); logs verdicts to `proof/ios-triangle-pixels.log` |
| `run-test.sh` | **the test entry point** — builds, runs the flow, fails unless all 6 pixel checks logged OK |
| `setup-ios-toolchain.sh` | fetches `iPhoneOS16.5.sdk` (theos/sdks sparse clone) into `~/ios-toolchain` — never committed |
| `build-ios.sh` | cross-compiles `triangle.c` to an arm64 Mach-O object against the iOS SDK, links a runnable arm64-apple-ios executable with `ld64.lld`, verifies both with `llvm-objdump` |

## Run it

```sh
# native: build + full display test (needs the sandbox's live sway session)
examples/ios-triangle/run-test.sh

# iOS cross-build (one-time SDK fetch, then build)
examples/ios-triangle/setup-ios-toolchain.sh
examples/ios-triangle/build-ios.sh

# Real unsigned IPA for a sideloader (run in the sandbox image)
examples/ios-triangle/build-ipa.sh
```

## How the app is testable without AT-SPI

A GL surface exposes no accessibility widgets, so the app mirrors its state
into the **window title** (`ios-triangle clicks=N bg=<name>`), which sway
reports and `ui wait --window` can assert. Rendering itself is verified by
pixel-sampling real `grim` screenshots — software mesa is deterministic, so
the checks match with delta 0.

## Toolchain notes / next steps

- Compiler: stock Arch `clang` targets `arm64-apple-ios` out of the box;
  `lld` provides `ld64.lld` (Mach-O linker). No cctools-port needed.
- The SDK comes from `github.com/theos/sdks` (redistribution is technically
  against the Xcode EULA — the clean route is extracting your own Xcode
  `.xip` with `xar` + `pbzx`).
- Next steps toward a device: build SDL for iOS as a static lib with this
  toolchain and replace the small native shell in `main_ios.m`. The first
  physical-device proof already packages `Payload/Triangle.app` as an unsigned
  IPA; iLoader can obtain a free-Apple-ID profile, sign it, and install it.
