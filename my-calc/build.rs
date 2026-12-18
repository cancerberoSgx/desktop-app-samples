//! Build script: cargo compiles and runs this *before* compiling the app.
//!
//! Its only job is Windows-specific: embed assets/icons/mycalc.ico into
//! mycalc.exe as a resource, so Explorer and the taskbar show the app icon.
//! (The window's own title-bar icon is set at runtime in src/main.rs, on
//! every OS.) On Linux and macOS this does nothing.

fn main() {
    // Re-run this script only if the icon changes, not on every build.
    println!("cargo:rerun-if-changed=assets/icons/mycalc.ico");

    // CARGO_CFG_TARGET_OS is the OS we're building *for* (which can differ
    // from the OS we're building *on* when cross-compiling).
    if std::env::var("CARGO_CFG_TARGET_OS").as_deref() == Ok("windows") {
        #[cfg(windows)]
        {
            let mut resource = winresource::WindowsResource::new();
            resource.set_icon("assets/icons/mycalc.ico");
            resource.compile().expect("failed to embed the Windows icon");
        }
    }
}
