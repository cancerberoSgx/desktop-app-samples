# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## What this is

A minimal calculator in Rust + egui (eframe). The only non-Python app in the monorepo;
the user is **learning Rust and egui** with it, so code is commented to teach: explain
each Rust/egui concept where it first appears, and keep that style in new code.

Product decisions, don't reverse without asking:
- Operators are only `+ - * / % ^` and parentheses (no functions, constants or variables yet).
- Input is multi-line, shows 3 lines and scrolls. Enter calculates, Shift+Enter is a new line;
  the whole input is one expression (newlines are whitespace).
- Ctrl+C copies the result unless text is selected in the input (then the normal copy
  happens); Ctrl+Shift+C copies the whole input. Both have copy buttons too.
- No sidebar; About is in the Help menu.

## Commands

```bash
cargo run
cargo test
cargo clippy --all-targets   # keep it warning-free
cargo fmt
python3 scripts/generate_icons.py   # after editing assets/icons/mycalc.svg
```

## Architecture

- `src/eval.rs` - pure logic, no egui: `evaluate(&str) -> Result<f64, EvalError>` and
  `format_number`. Grammar is in the module doc. Add tests there for any change.
- `src/app.rs` - `CalcApp` (state) + `impl eframe::App` (`ui()` runs every frame).
- `src/main.rs` - window options. `VERSION` and the window icon are compiled in with
  `include_str!`/`include_bytes!`; `Cargo.toml` intentionally has no version.

## egui gotchas found while building this (egui 0.38)

- Ctrl+C reaches the app as `Event::Copy`, not a key event; Ctrl+Shift+C is *not* a copy
  command to egui-winit, so it arrives as a normal `Key::C` event.
- `consume_key`/`matches_logically` ignore an extra Shift, so plain Enter is detected by
  scanning `i.events` and checking each event's own modifiers, before the TextEdit runs.
- A paste that adds many lines doesn't scroll to the cursor (the ScrollArea still has the
  old content height that frame); `input_area` re-scrolls one frame later.
- `egui::Panel::top/bottom(...).show(ui, ..)` and `App::ui(&mut self, ui, frame)` are the
  0.38 APIs; `Id::new` is deprecated (use `Id::unique` / `IdSalt`).
- The default font has no clipboard emoji that looks right; the copy buttons use `🗐`.

## Packaging

- AUR: `aur/PKGBUILD` builds from source with cargo (see the root `AUR.md`, "my-calc (Rust)").
- CI: `.github/workflows/my-calc-build.yml` - Linux, Windows (icon via `build.rs` +
  `winresource`), macOS universal `.app` (lipo + `macos/Info.plist`).
- Homepage: `docs/my-calc/index.html`; screenshots in `docs/my-calc/media/`.
