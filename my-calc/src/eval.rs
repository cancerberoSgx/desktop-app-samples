//! The math expression evaluator: turns text like `(123-45)*6/12` into a number.
//!
//! It works in two steps, the classic way most interpreters and compilers do:
//!
//! 1. **Tokenize** (lexing): split the text into tokens such as
//!    `Number(123.0)`, `Minus`, `LParen`, ... and drop whitespace.
//! 2. **Parse and evaluate** with *recursive descent*: one function per
//!    precedence level, each calling the next tighter one. The grammar, from
//!    loosest to tightest binding:
//!
//! ```text
//! expr    := term   (('+' | '-') term)*            left-associative
//! term    := unary  (('*' | '/' | '%') unary)*     left-associative
//! unary   := ('-' | '+') unary | power
//! power   := primary ('^' unary)?                  right-associative
//! primary := NUMBER | '(' expr ')'
//! ```
//!
//! Because `unary` is looser than `power`, `-2^2` is `-(2^2) = -4`, as in
//! ordinary math notation. Because the right side of `^` is `unary` (which
//! can contain another `^`), `2^3^2` is `2^(3^2) = 512`. `%` is the remainder
//! (`7 % 3 = 1`), not a percentage.
//!
//! Numbers are `f64` (64-bit floating point, like Python's `float`).

// `use` brings names into scope, like Python's `from x import y`.
use std::fmt;

/// One piece of the input. `#[derive(...)]` asks the compiler to generate
/// trait implementations for us: `Debug` (printable with `{:?}`), `Clone`,
/// `Copy` (cheap bitwise copy instead of a move) and `PartialEq` (`==`).
#[derive(Debug, Clone, Copy, PartialEq)]
enum Token {
    Number(f64),
    Plus,
    Minus,
    Star,
    Slash,
    Percent,
    Caret,
    LParen,
    RParen,
}

/// What can go wrong. Rust has no exceptions: functions that can fail return
/// `Result<T, EvalError>`, which is either `Ok(value)` or `Err(error)`, and
/// the caller must deal with both cases.
///
/// `pos` fields are character offsets into the input (0-based), so the UI
/// can tell the user *where* the problem is.
#[derive(Debug, Clone, PartialEq)]
pub enum EvalError {
    /// The input is empty or only whitespace.
    Empty,
    /// A character that isn't part of the language, e.g. `x` or `$`.
    UnexpectedChar {
        ch: char,
        pos: usize,
    },
    /// Something like `1.2.3`.
    BadNumber {
        text: String,
        pos: usize,
    },
    /// A token in the wrong place, e.g. the second `*` in `2 * * 3`.
    UnexpectedToken {
        pos: usize,
    },
    /// The input ended where more was expected, e.g. `2 +` or `(1`.
    UnexpectedEnd,
    /// A `(` without its `)`.
    UnclosedParen {
        pos: usize,
    },
    DivisionByZero {
        pos: usize,
    },
}

/// `Display` is the user-facing text of a value: what `format!("{}", err)`
/// and `err.to_string()` produce. Implementing a trait for a type is how Rust
/// does what other languages do with interfaces or `__str__`.
impl fmt::Display for EvalError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        // `match` must cover every variant: forget one and it won't compile.
        // Positions are shown 1-based, which is what people expect.
        match self {
            EvalError::Empty => write!(f, "Type an expression first"),
            EvalError::UnexpectedChar { ch, pos } => {
                write!(f, "Unexpected character '{ch}' at position {}", pos + 1)
            }
            EvalError::BadNumber { text, pos } => {
                write!(f, "Invalid number '{text}' at position {}", pos + 1)
            }
            EvalError::UnexpectedToken { pos } => {
                write!(f, "Unexpected symbol at position {}", pos + 1)
            }
            EvalError::UnexpectedEnd => write!(f, "The expression is incomplete"),
            EvalError::UnclosedParen { pos } => {
                write!(f, "The '(' at position {} is never closed", pos + 1)
            }
            EvalError::DivisionByZero { pos } => {
                write!(f, "Division by zero at position {}", pos + 1)
            }
        }
    }
}

/// Evaluates a whole expression. This is the module's only public function
/// (`pub`): everything else is private to this file.
///
/// Newlines count as whitespace, so a multi-line input is one expression.
pub fn evaluate(input: &str) -> Result<f64, EvalError> {
    // The `?` operator: if tokenize returns Err, return that error from
    // `evaluate` right away; if Ok, unwrap the value and continue.
    let tokens = tokenize(input)?;
    if tokens.is_empty() {
        return Err(EvalError::Empty);
    }
    let mut parser = Parser { tokens, index: 0 };
    let value = parser.expr()?;
    // Anything left over, like the `3` in `2 3`, is an error too.
    if let Some(&(_, pos)) = parser.tokens.get(parser.index) {
        return Err(EvalError::UnexpectedToken { pos });
    }
    Ok(value)
}

/// Splits the input into tokens, each paired with its character position.
///
/// `&str` is a borrowed string slice: we only read the caller's text, we
/// don't take ownership of it or copy it. `Vec<(Token, usize)>` is a growable
/// array (Python's `list`) of tuples.
fn tokenize(input: &str) -> Result<Vec<(Token, usize)>, EvalError> {
    // Collect into a Vec<char> so we can index by character position.
    // (Indexing a `str` directly works in bytes, not characters.)
    let chars: Vec<char> = input.chars().collect();
    let mut tokens = Vec::new();
    // `let mut`: variables are immutable unless you say otherwise.
    let mut i = 0;

    while i < chars.len() {
        let ch = chars[i];
        let simple = match ch {
            '+' => Some(Token::Plus),
            '-' => Some(Token::Minus),
            '*' => Some(Token::Star),
            '/' => Some(Token::Slash),
            '%' => Some(Token::Percent),
            '^' => Some(Token::Caret),
            '(' => Some(Token::LParen),
            ')' => Some(Token::RParen),
            _ => None,
        };

        if let Some(token) = simple {
            tokens.push((token, i));
            i += 1;
        } else if ch.is_whitespace() {
            i += 1;
        } else if ch.is_ascii_digit() || ch == '.' {
            // Consume the whole run of digits and dots, then let Rust's own
            // float parser decide if it's valid ("1.5" yes, "1.2.3" no).
            let start = i;
            while i < chars.len() && (chars[i].is_ascii_digit() || chars[i] == '.') {
                i += 1;
            }
            let text: String = chars[start..i].iter().collect();
            // `parse::<f64>()` returns a Result; `map_err` swaps its error
            // type for ours, and `?` returns it if parsing failed.
            let value = text.parse::<f64>().map_err(|_| EvalError::BadNumber {
                text: text.clone(),
                pos: start,
            })?;
            tokens.push((Token::Number(value), start));
        } else {
            return Err(EvalError::UnexpectedChar { ch, pos: i });
        }
    }
    Ok(tokens)
}

/// Parser state: the tokens, and how far we've read.
///
/// A `struct` holds data; methods are added separately in an `impl` block.
struct Parser {
    tokens: Vec<(Token, usize)>,
    index: usize,
}

impl Parser {
    /// Looks at the next token without consuming it. `Option<T>` is either
    /// `Some(value)` or `None`: Rust's replacement for null.
    fn peek(&self) -> Option<(Token, usize)> {
        // `.get()` returns None past the end instead of panicking;
        // `.copied()` turns Option<&(Token, usize)> into Option<(Token, usize)>.
        self.tokens.get(self.index).copied()
    }

    /// Consumes the next token. `&mut self` means this method may change the
    /// parser (it advances `index`), whereas `peek` only takes `&self`.
    fn next(&mut self) -> Option<(Token, usize)> {
        let token = self.peek();
        if token.is_some() {
            self.index += 1;
        }
        token
    }

    /// `expr := term (('+' | '-') term)*`
    fn expr(&mut self) -> Result<f64, EvalError> {
        let mut value = self.term()?;
        // `while let` loops as long as the pattern matches.
        while let Some((token @ (Token::Plus | Token::Minus), _)) = self.peek() {
            self.next();
            let rhs = self.term()?;
            if token == Token::Plus {
                value += rhs;
            } else {
                value -= rhs;
            }
        }
        Ok(value)
    }

    /// `term := unary (('*' | '/' | '%') unary)*`
    fn term(&mut self) -> Result<f64, EvalError> {
        let mut value = self.unary()?;
        while let Some((token @ (Token::Star | Token::Slash | Token::Percent), pos)) = self.peek() {
            self.next();
            let rhs = self.unary()?;
            value = match token {
                Token::Star => value * rhs,
                // f64 division by zero gives `inf` or `NaN` instead of
                // failing; for a calculator an explicit error is friendlier.
                Token::Slash | Token::Percent if rhs == 0.0 => {
                    return Err(EvalError::DivisionByZero { pos });
                }
                Token::Slash => value / rhs,
                Token::Percent => value % rhs,
                // The `while let` pattern above already ruled out every other
                // token, but the compiler can't see that, so we say so.
                _ => unreachable!(),
            };
        }
        Ok(value)
    }

    /// `unary := ('-' | '+') unary | power`
    fn unary(&mut self) -> Result<f64, EvalError> {
        match self.peek() {
            Some((Token::Minus, _)) => {
                self.next();
                Ok(-self.unary()?)
            }
            Some((Token::Plus, _)) => {
                self.next();
                self.unary()
            }
            _ => self.power(),
        }
    }

    /// `power := primary ('^' unary)?`
    fn power(&mut self) -> Result<f64, EvalError> {
        let base = self.primary()?;
        if let Some((Token::Caret, _)) = self.peek() {
            self.next();
            // Recursing into `unary` (not `primary`) makes `^`
            // right-associative and allows `2^-1`.
            let exponent = self.unary()?;
            return Ok(base.powf(exponent));
        }
        Ok(base)
    }

    /// `primary := NUMBER | '(' expr ')'`
    fn primary(&mut self) -> Result<f64, EvalError> {
        match self.next() {
            Some((Token::Number(value), _)) => Ok(value),
            Some((Token::LParen, open_pos)) => {
                let value = self.expr()?;
                match self.next() {
                    Some((Token::RParen, _)) => Ok(value),
                    Some((_, pos)) => Err(EvalError::UnexpectedToken { pos }),
                    None => Err(EvalError::UnclosedParen { pos: open_pos }),
                }
            }
            Some((_, pos)) => Err(EvalError::UnexpectedToken { pos }),
            None => Err(EvalError::UnexpectedEnd),
        }
    }
}

/// Formats a result for display: whole numbers without a trailing `.0`, and
/// the tiny binary rounding errors of floating point hidden, so `0.1 + 0.2`
/// shows `0.3` and not `0.30000000000000004`.
pub fn format_number(value: f64) -> String {
    if value.is_nan() {
        return "Not a number".to_string();
    }
    if value.is_infinite() {
        return if value > 0.0 { "∞" } else { "-∞" }.to_string();
    }
    let magnitude = value.abs();
    // Very large or very small numbers read better in scientific notation.
    if magnitude != 0.0 && !(1e-9..1e15).contains(&magnitude) {
        return format!("{value:e}");
    }
    // Round to 12 significant digits total, then drop trailing zeros.
    let integer_digits = if magnitude >= 1.0 {
        magnitude.log10().floor() as i32 + 1
    } else {
        0
    };
    let decimals = (12 - integer_digits).max(0) as usize;
    let text = format!("{value:.decimals$}");
    let text = if text.contains('.') {
        text.trim_end_matches('0').trim_end_matches('.')
    } else {
        &text
    };
    // Avoid showing "-0".
    if text == "-0" {
        "0".to_string()
    } else {
        text.to_string()
    }
}

// Unit tests live next to the code they test. `#[cfg(test)]` means this
// module is only compiled by `cargo test`, never into the app itself.
#[cfg(test)]
mod tests {
    use super::*;

    /// Shorthand for "evaluate and expect success".
    fn eval(input: &str) -> f64 {
        evaluate(input).unwrap_or_else(|err| panic!("{input:?} failed: {err}"))
    }

    #[test]
    fn the_example_from_the_spec() {
        assert_eq!(eval("(123-45)*6/12"), 39.0);
    }

    #[test]
    fn precedence_and_associativity() {
        assert_eq!(eval("1 + 2 * 3"), 7.0);
        assert_eq!(eval("(1 + 2) * 3"), 9.0);
        assert_eq!(eval("10 - 4 - 3"), 3.0);
        assert_eq!(eval("2 ^ 3 ^ 2"), 512.0);
        assert_eq!(eval("-2 ^ 2"), -4.0);
        assert_eq!(eval("2 ^ -1"), 0.5);
        assert_eq!(eval("7 % 3"), 1.0);
        assert_eq!(eval("2 * 7 % 4"), 2.0);
        assert_eq!(eval("--3"), 3.0);
    }

    #[test]
    fn decimals_whitespace_and_newlines() {
        assert_eq!(eval(".5 + 1.25"), 1.75);
        assert_eq!(eval("  (1 +\n 2)\n * 3 "), 9.0);
    }

    #[test]
    fn errors() {
        assert_eq!(evaluate("   "), Err(EvalError::Empty));
        assert_eq!(
            evaluate("2 + x"),
            Err(EvalError::UnexpectedChar { ch: 'x', pos: 4 })
        );
        assert_eq!(evaluate("2 +"), Err(EvalError::UnexpectedEnd));
        assert_eq!(evaluate("(1 + 2"), Err(EvalError::UnclosedParen { pos: 0 }));
        assert_eq!(evaluate("1 + 2)"), Err(EvalError::UnexpectedToken { pos: 5 }));
        assert_eq!(evaluate("2 3"), Err(EvalError::UnexpectedToken { pos: 2 }));
        assert_eq!(evaluate("1 / (2 - 2)"), Err(EvalError::DivisionByZero { pos: 2 }));
        assert!(matches!(evaluate("1.2.3"), Err(EvalError::BadNumber { .. })));
    }

    #[test]
    fn formatting() {
        assert_eq!(format_number(39.0), "39");
        assert_eq!(format_number(0.1 + 0.2), "0.3");
        assert_eq!(format_number(-2.5), "-2.5");
        assert_eq!(format_number(1.0 / 3.0), "0.333333333333");
        assert_eq!(format_number(-0.0), "0");
        assert_eq!(format_number(2f64.powi(60)), "1.152921504606847e18");
    }
}
