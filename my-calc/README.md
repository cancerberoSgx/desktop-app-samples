# My Calc

A tiny native calculator written in Rust with [egui](https://github.com/emilk/egui):
type a math expression like `(123-45)*6/12`, press Enter, and the result appears
at the bottom.

[Homepage](https://cancerberosgx.github.io/desktop-app-samples/my-calc/)

## Using it

| Key | Action |
|---|---|
| Enter | Calculate |
| Shift+Enter | New line in the input |
| Ctrl+C | Copy the result (when no text is selected in the input; otherwise copies the selection as usual) |
| Ctrl+Shift+C | Copy the whole expression |

Both copy actions also have buttons next to the input and the result.

Supported: `+ - * / % ^`, parentheses, decimals and negative numbers.
`%` is the remainder (`7 % 3 = 1`), `^` is a power and binds right-to-left
(`2^3^2 = 512`), and `-2^2 = -4` as in normal math notation. Line breaks
count as spaces, so a multi-line input is a single expression.

## Building and running

Needs Rust (on Arch: `sudo pacman -S rust`; elsewhere see
https://www.rust-lang.org/tools/install).

```bash
cargo run              # debug build, starts the app
cargo run --release    # optimized build (slower to compile, smaller and faster binary)
cargo test             # unit tests for the expression evaluator
cargo clippy           # linter
cargo fmt              # formatter (settings in rustfmt.toml)
```

The first build downloads and compiles about 200 crates, which takes a few
minutes; later builds only recompile what changed.

## Project layout

```
Cargo.toml            dependencies and build settings (Cargo.lock pins exact versions)
build.rs              embeds the .ico into mycalc.exe on Windows
VERSION               the app version - the only place to change it
src/main.rs           entry point: window options, starts eframe
src/app.rs            the UI (egui is immediate mode: the whole UI is redrawn each frame)
src/eval.rs           tokenizer + recursive descent parser/evaluator, with unit tests
assets/icons/         mycalc.svg and the PNG/ICO/ICNS files generated from it
scripts/generate_icons.py   regenerates assets/icons/ from the SVG
macos/Info.plist      template for the macOS .app bundle built in CI
aur/                  Arch Linux package (PKGBUILD, .SRCINFO, .desktop file)
```

## Releases

Same scheme as every app in this repo (see the root `README.md`, "Versioning"):

```bash
python3 scripts/bump-app-version-complete.py my-calc --patch   # from the repo root
```

That bumps `VERSION` + the PKGBUILD, commits, tags `my-calc-vX.Y.Z` and pushes;
the tag triggers `.github/workflows/my-calc-build.yml`, which runs the tests,
builds Linux, Windows and macOS (universal `.app`) zips and publishes them as
GitHub Releases. The AUR side is described in the root `AUR.md`.
