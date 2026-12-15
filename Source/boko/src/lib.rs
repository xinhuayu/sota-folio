//! # boko
//!
//! A high-performance, format-agnostic ebook processing engine.
//!
//! ## Architecture
//!
//! Boko uses an **Importer** architecture for reading ebooks:
//! - `Book` is the runtime handle that wraps format-specific backends
//! - `Importer` trait defines the interface for format backends
//! - Lazy loading via `ByteSource` for efficient random access
//!
//! ## Supported Formats
//!
//! | Format   | Read | Write |
//! |----------|------|-------|
//! | KFX      | ✓    | ✓     |
//! | AZW3     | ✓    | ✓     |
//! | EPUB     | ✓    | ✓     |
//! | MOBI     | ✓    | -     |
//! | Markdown | -    | ✓     |
//!
//! ## Quick Start
//!
//! ```no_run
//! use boko::Book;
//!
//! let mut book = Book::open("input.epub")?;
//! println!("Title: {}", book.metadata().title);
//!
//! // Iterate chapters (collect spine first to avoid borrow issues)
//! let spine: Vec<_> = book.spine().to_vec();
//! for entry in spine {
//!     let content = book.load_raw(entry.id)?;
//!     println!("Chapter: {} bytes", content.len());
//! }
//! # Ok::<(), boko::Error>(())
//! ```

#![warn(missing_docs)]

mod book;
pub(crate) mod dom;
pub mod error;
pub mod export;
pub mod import;
pub(crate) mod io;
pub(crate) mod markdown;
pub mod math;
pub mod model;
pub mod optimize;
mod resolved;
pub mod style;

pub(crate) mod epub;
/// KFX format internals (Ion codec, container layout, symbol tables).
///
/// Exposed for boko's own tooling (`boko kfx-dump`, fuzz targets, fixture
/// generators) — **not** part of the stable API; contents may change in any
/// release without a major-version bump.
#[doc(hidden)]
pub mod kfx;
pub(crate) mod mobi;

pub(crate) mod util;

#[cfg(feature = "wasm")]
pub mod wasm;

// Error handling
pub use error::{Error, Result};

// Primary exports from model
pub use model::{
    Book, Chapter, ContentBlock, Format, Metadata, Node, NodeId, Resource, Role, SectionNode,
    SectionTree, SemanticMap, TextRange, TocEntry, extract_section_tree,
};

// Primary exports from style
pub use style::{ComputedStyle, ListStyleType, Origin, StyleId, StylePool, Stylesheet, ToCss};

// Primary exports from dom
pub use dom::compile_html;

// Primary exports from other modules
pub use export::{
    Azw3Config, Azw3Exporter, EpubConfig, EpubExporter, Exporter, KfxExporter, MarkdownConfig,
    MarkdownExporter,
};
pub use import::{ChapterId, Importer, SpineEntry};
pub use io::{ByteSource, FileSource};

#[cfg(test)]
extern crate self as boko;
#[cfg(test)]
#[path = "../tests/common/mod.rs"]
mod test_support;

// Exercise cover separation, large resources and cross-section navigation
// without requiring an external file or writing to a shared temporary path.
#[cfg(test)]
fn generated_layout() -> Book {
    use test_support::{Doc, EpubBuilder, Nav};
    use std::io::Cursor;

    let mut state = 42u32;
    let pixels = image::RgbImage::from_fn(400, 400, |_, _| {
        state = state.wrapping_mul(1664525).wrapping_add(1013904223);
        let [_, r, g, b] = state.to_le_bytes();
        image::Rgb([r, g, b])
    });
    let mut png = Cursor::new(Vec::new());
    pixels.write_to(&mut png, image::ImageFormat::Png).unwrap();
    let mut links = String::new();
    let mut notes = String::new();
    for n in 1..=48 {
        links.push_str(&format!(r#"<p id="r{n}"><a href="endnotes.xhtml#n{n}">{n}</a></p>"#));
        notes.push_str(&format!(r#"<p id="n{n}"><a href="body.xhtml#r{n}">{n}</a></p>"#));
    }
    EpubBuilder::new("Document 01")
        .cover_png()
        .image("images/titlepage.png", png.into_inner())
        .css(".hidden { display: none; }")
        .doc(Doc::new("text/titlepage.xhtml", "01",
            r#"<div><span class="hidden">01</span><img src="../images/titlepage.png" alt="01"/></div>"#))
        .doc(Doc::new("text/body.xhtml", "02", &links))
        .doc(Doc::new("text/endnotes.xhtml", "03", &notes))
        .nav(vec![Nav::new("02", "text/body.xhtml"), Nav::new("03", "text/endnotes.xhtml")])
        .book()
}
