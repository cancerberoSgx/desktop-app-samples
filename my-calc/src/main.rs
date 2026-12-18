//! Entry point: opens the native window and hands control to egui.
//!
//! Rust projects are split into *modules*: `mod app;` below tells the compiler
//! to include src/app.rs as the module `app`, and the same for src/eval.rs.

// In release builds on Windows, don't open a console window next to the app.
// (`#![...]` is an attribute on the whole crate. `cfg_attr` applies it only
// when the condition holds, so debug builds keep the console for println!.)
#![cfg_attr(not(debug_assertions), windows_subsystem = "windows")]

mod app;
mod eval;

use eframe::egui;

/// The app's version, baked in at compile time from ../VERSION.
/// `include_str!` reads the file while compiling and turns it into a string
/// constant, so the binary needs no file next to it at runtime.
pub const VERSION: &str = include_str!("../VERSION");

/// Same idea for the window icon: the PNG's bytes become part of the binary.
const ICON_PNG: &[u8] = include_bytes!("../assets/icons/mycalc-256.png");

/// `main` returns `eframe::Result`, so a failure to open the window (no
/// display, no OpenGL driver...) is printed as an error instead of a panic.
fn main() -> eframe::Result {
    let icon = eframe::icon_data::from_png_bytes(ICON_PNG).expect("the bundled icon is a valid PNG");

    let options = eframe::NativeOptions {
        viewport: egui::ViewportBuilder::default()
            .with_title("My Calc")
            // On Linux the app_id is what the .desktop file's StartupWMClass
            // matches, so the right icon shows in the dock/taskbar.
            .with_app_id("mycalc")
            .with_icon(icon)
            .with_inner_size([440.0, 300.0])
            .with_min_inner_size([300.0, 200.0]),
        // `..Default::default()` fills every field we didn't set with its
        // default value (struct update syntax).
        ..Default::default()
    };

    // run_native takes ownership of the window and runs the event loop until
    // the window closes. The closure (`|cc| ...`, like a lambda) builds our
    // app once the window and its rendering context exist.
    eframe::run_native(
        "My Calc",
        options,
        Box::new(|cc| Ok(Box::new(app::CalcApp::new(cc)))),
    )
}
