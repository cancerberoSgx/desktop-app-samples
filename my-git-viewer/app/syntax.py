"""Syntax highlighting for wx.stc editors, with the lexers built into it."""

import os
import re
from typing import Dict, NamedTuple, Optional

import wx
import wx.stc as stc


class _Language(NamedTuple):
    # Names of wx.stc constants, as older wxPython versions lack some lexers.
    lexer: str
    style_prefix: str
    keywords: str = ""


_C_LIKE = (
    "break case catch class const continue default do else enum extends false final finally for if implements import "
    "in instanceof interface new null package private protected public return static super switch this throw true try "
    "void while "
)
_JAVASCRIPT = _Language("STC_LEX_CPP", "STC_C_", _C_LIKE + (
    "abstract any as async await boolean debugger declare delete export from function get keyof let namespace never "
    "number of readonly satisfies set string symbol type typeof undefined unknown var with yield"
))
_C = _Language("STC_LEX_CPP", "STC_C_", _C_LIKE + (
    "auto bool char constexpr delete double explicit extern float friend goto inline int long mutable namespace "
    "noexcept nullptr operator override register short signed sizeof struct template typedef typename union unsigned "
    "using virtual volatile"
))
_JVM = _Language("STC_LEX_CPP", "STC_C_", _C_LIKE + (
    "abstract as assert async await base bool boolean byte char companion data decimal double event float foreach fun "
    "get int internal is lateinit long namespace object open operator out override params readonly record ref sealed "
    "set short string struct suspend synchronized throws transient using val var virtual volatile when where yield"
))
_GO = _Language("STC_LEX_CPP", "STC_C_", (
    "any bool break byte case chan const continue default defer else error fallthrough false float32 float64 for func "
    "go goto if import int int32 int64 interface map nil package range return rune select string struct switch true "
    "type uint uint32 uint64 var"
))
_SWIFT = _Language("STC_LEX_CPP", "STC_C_", _C_LIKE + (
    "as associatedtype async await defer deinit extension fileprivate func get guard init inout internal is lazy let "
    "mutating nil open override protocol rethrows self Self set some struct subscript throws typealias var weak where"
))
_RUST = _Language("STC_LEX_RUST", "STC_RUST_", (
    "as async await break const continue crate dyn else enum extern false fn for if impl in let loop match mod move "
    "mut pub ref return self Self static struct super trait true type unsafe use where while"
))
_PYTHON = _Language("STC_LEX_PYTHON", "STC_P_", (
    "False None True and as assert async await break case class continue def del elif else except finally for from "
    "global if import in is lambda match nonlocal not or pass raise return self try while with yield"
))
_RUBY = _Language("STC_LEX_RUBY", "STC_RB_", (
    "alias and begin break case class def defined? do else elsif end ensure false for if in module next nil not or "
    "redo rescue retry return self super then true undef unless until when while yield"
))
_PHP = _Language("STC_LEX_PHPSCRIPT", "STC_HPHP_", (
    "abstract and array as break case catch class clone const continue declare default do echo else elseif empty "
    "endforeach endif enum extends false final finally fn for foreach function global if implements include instanceof "
    "interface isset list match namespace new null or print private protected public readonly require require_once "
    "return static switch throw trait true try unset use var while yield"
))
_SHELL = _Language("STC_LEX_BASH", "STC_SH_", (
    "break case continue declare do done elif else esac eval exec exit export fi for function if in local readonly "
    "return select set shift source then trap unset until while"
))
_SQL = _Language("STC_LEX_SQL", "STC_SQL_", (
    "add all alter and as asc begin between by case cast check column commit constraint create cross default delete "
    "desc distinct drop else end exists foreign from full group having if in index inner insert into is join key left "
    "like limit not null offset on or order outer primary references replace returning right rollback select set table "
    "then transaction trigger union unique update using values view when where with"
))
_HTML = _Language("STC_LEX_HTML", "STC_H_")
_XML = _Language("STC_LEX_XML", "STC_H_")
_CSS = _Language("STC_LEX_CSS", "STC_CSS_")
_JSON = _Language("STC_LEX_JSON", "STC_JSON_", "true false null")
_YAML = _Language("STC_LEX_YAML", "STC_YAML_", "true false null yes no")
_PROPERTIES = _Language("STC_LEX_PROPERTIES", "STC_PROPS_")
_MAKEFILE = _Language("STC_LEX_MAKEFILE", "STC_MAKE_")
_MARKDOWN = _Language("STC_LEX_MARKDOWN", "STC_MARKDOWN_")

_BY_EXTENSION: Dict[str, _Language] = {
    extension: language
    for extensions, language in (
        ("js jsx mjs cjs ts tsx mts cts", _JAVASCRIPT),
        ("c h cc cpp cxx hh hpp hxx ino m mm", _C),
        ("java kt kts cs scala groovy gradle dart", _JVM),
        ("go", _GO),
        ("swift", _SWIFT),
        ("rs", _RUST),
        ("py pyi pyw spec", _PYTHON),
        ("rb rake gemspec", _RUBY),
        ("php", _PHP),
        ("sh bash zsh ksh install", _SHELL),
        ("sql", _SQL),
        ("html htm vue svelte", _HTML),
        ("xml svg xsd xsl plist csproj xaml", _XML),
        ("css scss less", _CSS),
        ("json jsonc webmanifest", _JSON),
        ("yml yaml", _YAML),
        ("ini cfg conf toml properties env desktop editorconfig", _PROPERTIES),
        ("mk mak", _MAKEFILE),
        ("md markdown", _MARKDOWN),
    )
    for extension in extensions.split()
}
_BY_NAME: Dict[str, _Language] = {
    "makefile": _MAKEFILE,
    "dockerfile": _SHELL,
    "pkgbuild": _SHELL,
    "gemfile": _RUBY,
    "rakefile": _RUBY,
    "jenkinsfile": _JVM,
    ".bashrc": _SHELL,
    ".zshrc": _SHELL,
    ".env": _PROPERTIES,
    ".gitconfig": _PROPERTIES,
    ".editorconfig": _PROPERTIES,
}

# Each lexer has its own style constants, but names them consistently: the
# first pattern found in the name gives the style's colour.
_STYLE_COLORS = (
    (re.compile("COMMENT"), "comment"),
    (re.compile("STRING|CHARACTER|TRIPLE|VERBATIM|HERE_Q|BACKTICKS|REGEX|^CODE"), "string"),
    (re.compile("NUMBER"), "number"),
    (re.compile("WORD|^TAG|HEADER|SECTION|DIRECTIVE|^XML"), "keyword"),
    (re.compile("DEFNAME|CLASSNAME|PROPERTYNAME|ATTRIBUTE|DECORATOR|PREPROCESSOR|MACRO|SCALAR|VARIABLE|TARGET|^KEY$"
                "|^CLASS$|^ID$|LINK"), "name"),
)
_LIGHT = {"comment": "#6a737d", "string": "#0b4f9c", "number": "#9a4a00", "keyword": "#b3172b", "name": "#6531b5"}
_DARK = {"comment": "#8b949e", "string": "#a5d6ff", "number": "#f2b36b", "keyword": "#ff8b83", "name": "#d2a8ff"}


def _language_for(path: str) -> Optional[_Language]:
    name = os.path.basename(path).lower()
    return _BY_NAME.get(name) or _BY_EXTENSION.get(os.path.splitext(name)[1][1:])


def apply_syntax(editor: stc.StyledTextCtrl, path: str, dark: bool) -> None:
    """Highlight `editor` as the language of `path`, or as plain text if
    unknown. Resets every style to STC_STYLE_DEFAULT first."""
    editor.StyleClearAll()
    language = _language_for(path)
    lexer = getattr(stc, language.lexer, None) if language else None
    if language is None or lexer is None:
        editor.SetLexer(stc.STC_LEX_NULL)
        return
    editor.SetLexer(lexer)
    editor.SetKeyWords(0, language.keywords)
    editor.SetProperty("lexer.cpp.backquoted.strings", "1")
    editor.SetProperty("lexer.json.allow.comments", "1")
    colors = _DARK if dark else _LIGHT
    for constant in dir(stc):
        if not constant.startswith(language.style_prefix):
            continue
        style = constant[len(language.style_prefix):]
        if language in (_YAML, _CSS) and style == "IDENTIFIER":
            color: Optional[str] = "name"  # The key of a "key: value".
        else:
            color = next((color for pattern, color in _STYLE_COLORS if pattern.search(style)), None)
        if color:
            editor.StyleSetForeground(getattr(stc, constant), wx.Colour(colors[color]))
