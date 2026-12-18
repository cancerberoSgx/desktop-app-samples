//! The calculator window.
//!
//! egui is an *immediate mode* GUI library, which is different from
//! wxPython/Qt/GTK ("retained mode"). There are no widget objects that live
//! between frames and no callbacks. Instead, eframe calls [`CalcApp::ui`]
//! every time the window needs repainting (on every mouse move, key press,
//! etc.), and that function describes the whole UI from scratch:
//!
//! ```ignore
//! if ui.button("Copy").clicked() {   // draws the button AND reports
//!     copy_something();              // whether it was clicked this frame
//! }
//! ```
//!
//! The app's state is just the fields of the `CalcApp` struct; the UI code
//! reads and writes them directly. egui keeps only small bits of widget state
//! (focus, cursor position, scroll offset) itself, keyed by widget id.

use eframe::egui;
use egui::{Key, KeyboardShortcut, Modifiers};

use crate::eval;

/// Enter evaluates; Shift+Enter inserts a new line in the input instead.
const NEWLINE_SHORTCUT: KeyboardShortcut = KeyboardShortcut::new(Modifiers::SHIFT, Key::Enter);
/// Copies the whole input. Modifiers::COMMAND is Ctrl, or Cmd on macOS.
const COPY_INPUT_SHORTCUT: KeyboardShortcut =
    KeyboardShortcut::new(Modifiers::COMMAND.plus(Modifiers::SHIFT), Key::C);

/// How many text lines the input shows before it starts scrolling.
const INPUT_VISIBLE_ROWS: usize = 3;
/// How long the "Copied" message stays visible, in seconds.
const COPIED_MESSAGE_SECONDS: f64 = 1.5;

/// All of the app's state.
pub struct CalcApp {
    /// What the user typed. `String` is an owned, growable string, as opposed
    /// to `&str`, which only borrows someone else's.
    input: String,
    /// The outcome of the last evaluation, or None before the first one.
    result: Option<Result<f64, eval::EvalError>>,
    /// The message shown after copying, and when it was shown.
    copied: Option<(String, f64)>,
    show_about: bool,
    /// Set when the input changed, so the next frame scrolls the cursor
    /// into view (see `input_area`).
    scroll_to_cursor: bool,
}

impl CalcApp {
    /// Called once by eframe, before the first frame.
    pub fn new(cc: &eframe::CreationContext<'_>) -> Self {
        // Slightly larger text than egui's default, since it's a calculator.
        cc.egui_ctx.all_styles_mut(|style| {
            for font in style.text_styles.values_mut() {
                font.size *= 1.15;
            }
        });

        // The last expression in a block, without a `;`, is its value:
        // this struct is what `new` returns.
        Self {
            input: String::new(),
            result: None,
            copied: None,
            show_about: false,
            scroll_to_cursor: false,
        }
    }

    fn evaluate(&mut self) {
        self.result = Some(eval::evaluate(&self.input));
    }

    /// The result as text, for copying. None when there is no valid result.
    fn result_text(&self) -> Option<String> {
        // `as_ref()` borrows what's inside the Option instead of moving it
        // out, and `.ok()` turns a Result into an Option, dropping the error.
        let value = self.result.as_ref()?.as_ref().ok()?;
        Some(eval::format_number(*value))
    }

    fn copy(&mut self, ctx: &egui::Context, text: String, what: &str) {
        ctx.copy_text(text);
        let now = ctx.input(|i| i.time);
        self.copied = Some((format!("Copied {what}"), now));
    }

    fn copy_input(&mut self, ctx: &egui::Context) {
        if self.input.trim().is_empty() {
            return;
        }
        self.copy(ctx, self.input.clone(), "expression");
    }

    fn copy_result(&mut self, ctx: &egui::Context) {
        // `if let` runs the block only when the pattern matches (Some here).
        if let Some(text) = self.result_text() {
            self.copy(ctx, text, "result");
        }
    }

    fn menu_bar(&mut self, ui: &mut egui::Ui) {
        egui::MenuBar::new().ui(ui, |ui| {
            ui.menu_button("File", |ui| {
                if ui.button("Quit").clicked() {
                    ui.send_viewport_cmd(egui::ViewportCommand::Close);
                }
            });
            ui.menu_button("Help", |ui| {
                if ui.button("About My Calc").clicked() {
                    self.show_about = true;
                }
            });
        });
    }

    /// The bottom part of the window: the result and its copy button.
    fn result_panel(&mut self, ui: &mut egui::Ui) {
        ui.add_space(6.0);
        ui.horizontal(|ui| {
            let copy_enabled = self.result_text().is_some();
            // right_to_left layout so the button sticks to the right edge and
            // the result label takes whatever space is left.
            ui.with_layout(egui::Layout::right_to_left(egui::Align::Center), |ui| {
                let copy_button = ui
                    .add_enabled(copy_enabled, egui::Button::new("🗐"))
                    .on_hover_text("Copy result (Ctrl+C)");
                if copy_button.clicked() {
                    self.copy_result(ui.ctx());
                }

                ui.with_layout(egui::Layout::left_to_right(egui::Align::Center), |ui| {
                    // `match` on a reference: the patterns bind references to
                    // the inner values instead of moving them out.
                    match &self.result {
                        None => {
                            ui.weak("Press Enter to calculate");
                        }
                        Some(Ok(value)) => {
                            let text = format!("= {}", eval::format_number(*value));
                            ui.add(
                                egui::Label::new(egui::RichText::new(text).size(26.0).strong())
                                    .selectable(false)
                                    .truncate(),
                            )
                            .on_hover_text(eval::format_number(*value));
                        }
                        Some(Err(error)) => {
                            ui.colored_label(ui.visuals().error_fg_color, error.to_string());
                        }
                    }
                });
            });
        });
        ui.add_space(6.0);
    }

    /// The input area with its copy button. Returns whether the input has a
    /// text selection, which decides what Ctrl+C does (see `shortcuts`).
    fn input_area(&mut self, ui: &mut egui::Ui) -> bool {
        // Height of exactly INPUT_VISIBLE_ROWS lines of monospace text.
        let row_height = ui.text_style_height(&egui::TextStyle::Monospace);
        let text_height = row_height * INPUT_VISIBLE_ROWS as f32;

        let mut has_selection = false;
        ui.horizontal_top(|ui| {
            let button_width = 32.0;
            let frame_width = ui.available_width() - button_width - ui.spacing().item_spacing.x;

            // The border is drawn by this Frame *around* the scroll area, and
            // the text box inside has no frame of its own. That way the border
            // stays put while the text scrolls inside it.
            let visuals = ui.visuals();
            egui::Frame::new()
                .fill(visuals.text_edit_bg_color())
                .stroke(visuals.widgets.inactive.bg_stroke)
                .corner_radius(visuals.widgets.inactive.corner_radius)
                .inner_margin(6)
                .show(ui, |ui| {
                    // The frame adds its margin around this width.
                    ui.set_width(frame_width - 12.0);
                    egui::ScrollArea::vertical()
                        .max_height(text_height)
                        .min_scrolled_height(text_height)
                        .auto_shrink([false, false])
                        .show(ui, |ui| {
                            let output = egui::TextEdit::multiline(&mut self.input)
                                .id_salt("expression")
                                .font(egui::TextStyle::Monospace)
                                .hint_text("(123-45)*6/12")
                                .frame(egui::Frame::NONE)
                                .margin(0)
                                .desired_rows(INPUT_VISIBLE_ROWS)
                                .desired_width(f32::INFINITY)
                                .return_key(NEWLINE_SHORTCUT)
                                .show(ui);

                            // Keep the input focused so you can type right away.
                            if !output.response.has_focus() && !self.show_about {
                                output.response.request_focus();
                            }
                            has_selection = output.cursor_range.is_some_and(|range| !range.is_empty());

                            // The text box already scrolls to the cursor when
                            // the text changes, but when a paste adds many
                            // lines at once, the scroll area still has the old,
                            // shorter content height that frame and can't
                            // scroll far enough. So we scroll again one frame
                            // later, once the new height is known.
                            if self.scroll_to_cursor {
                                self.scroll_to_cursor = false;
                                if let Some(range) = output.cursor_range {
                                    let rect = output.galley.pos_from_cursor(range.primary);
                                    ui.scroll_to_rect(rect.translate(output.galley_pos.to_vec2()), None);
                                }
                            }
                            if output.response.changed() {
                                self.scroll_to_cursor = true;
                                ui.ctx().request_repaint();
                            }
                        });
                });

            let copy_button = ui
                .add_enabled(!self.input.trim().is_empty(), egui::Button::new("🗐"))
                .on_hover_text("Copy expression (Ctrl+Shift+C)");
            if copy_button.clicked() {
                self.copy_input(ui.ctx());
            }
        });
        has_selection
    }

    /// Keyboard shortcuts that aren't tied to a single widget.
    ///
    /// Ctrl+C reaches egui as an `Event::Copy`, not as a key press. The text
    /// box already handles it by copying its selection, so we only copy the
    /// result when nothing is selected. Ctrl+Shift+C is not a copy command
    /// to egui, so it arrives as an ordinary key press we can consume.
    fn shortcuts(&mut self, ctx: &egui::Context, input_has_selection: bool) {
        let copy_pressed = ctx.input(|i| i.events.iter().any(|e| matches!(e, egui::Event::Copy)));
        if copy_pressed && !input_has_selection {
            self.copy_result(ctx);
        }
        if ctx.input_mut(|i| i.consume_shortcut(&COPY_INPUT_SHORTCUT)) {
            self.copy_input(ctx);
        }
    }

    fn about_dialog(&mut self, ctx: &egui::Context) {
        let modal = egui::Modal::new(egui::Id::unique("about")).show(ctx, |ui| {
            ui.set_width(300.0);
            ui.heading("My Calc");
            ui.label(format!("Version {}", crate::VERSION.trim()));
            ui.add_space(8.0);
            ui.label("A tiny calculator built with Rust and egui.");
            ui.label("Supports + - * / % ^ and parentheses.");
            ui.add_space(8.0);
            egui::Grid::new("shortcuts")
                .num_columns(2)
                .spacing([16.0, 2.0])
                .show(ui, |ui| {
                    for (keys, action) in [
                        ("Enter", "Calculate"),
                        ("Shift+Enter", "New line"),
                        ("Ctrl+C", "Copy result"),
                        ("Ctrl+Shift+C", "Copy expression"),
                    ] {
                        ui.monospace(keys);
                        ui.weak(action);
                        ui.end_row();
                    }
                });
            ui.add_space(8.0);
            ui.hyperlink_to(
                "Source code",
                "https://github.com/cancerberoSgx/desktop-app-samples/tree/main/my-calc",
            );
            ui.add_space(8.0);
            ui.button("Close").clicked()
        });
        // `modal.inner` is what the closure returned: whether Close was clicked.
        if modal.inner || modal.should_close() {
            self.show_about = false;
        }
    }
}

/// `impl eframe::App for CalcApp` is what makes CalcApp usable by eframe:
/// we implement the trait's required method, `ui`.
impl eframe::App for CalcApp {
    fn ui(&mut self, ui: &mut egui::Ui, _frame: &mut eframe::Frame) {
        let ctx = ui.ctx().clone();

        // Handle Enter *before* the text box runs, and remove it from this
        // frame's events, so the box never sees it. Shift+Enter is left alone;
        // the box treats it as a new line (see NEWLINE_SHORTCUT).
        //
        // We check each key event's own modifiers rather than the frame's
        // current ones (`i.modifiers`): one frame can contain several quick
        // key presses, and Shift may have been released by the frame's end.
        if !self.show_about {
            let enter = ctx.input_mut(|i| {
                let mut found = false;
                // `retain` keeps the events the closure returns true for.
                i.events.retain(|event| {
                    let is_plain_enter = matches!(
                        event,
                        egui::Event::Key { key: Key::Enter, pressed: true, modifiers, .. } if !modifiers.shift
                    );
                    found |= is_plain_enter;
                    !is_plain_enter
                });
                found
            });
            if enter {
                self.evaluate();
            }
        }

        // Panels are laid out in the order they are added: top and bottom
        // panels first take their slice of the window, and the central panel
        // fills what's left.
        egui::Panel::top("menu").show(ui, |ui| self.menu_bar(ui));
        egui::Panel::bottom("result").show(ui, |ui| self.result_panel(ui));

        let mut input_has_selection = false;
        egui::CentralPanel::default().show(ui, |ui| {
            input_has_selection = self.input_area(ui);

            ui.horizontal(|ui| {
                if ui.button("Calculate").on_hover_text("Enter").clicked() {
                    self.evaluate();
                }
                if ui.button("Clear").clicked() {
                    self.input.clear();
                    self.result = None;
                }
                // The "Copied ..." message, which disappears after a moment.
                if let Some((message, shown_at)) = &self.copied {
                    let age = ui.input(|i| i.time) - shown_at;
                    if age < COPIED_MESSAGE_SECONDS {
                        ui.weak(format!("✔ {message}"));
                        // Nothing else may trigger a repaint, so ask for one
                        // when the message should disappear.
                        ui.ctx()
                            .request_repaint_after_secs((COPIED_MESSAGE_SECONDS - age) as f32);
                    }
                }
            });
        });

        if !self.show_about {
            self.shortcuts(&ctx, input_has_selection);
        }
        if self.show_about {
            self.about_dialog(&ctx);
        }
    }
}
