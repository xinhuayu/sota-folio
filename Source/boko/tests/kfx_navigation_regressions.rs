mod common;

use std::io::Cursor;

use boko::export::KfxExporter;
use boko::model::{AnchorTarget, Book, ChapterId, Format, LandmarkType, Role};
use common::{Doc, EpubBuilder, Nav, tiny_png};

fn export(book: &Book) -> (Book, Vec<String>) {
    let mut out = Cursor::new(Vec::new());
    let warnings = KfxExporter::new()
        .export_with_warnings(book, &mut out)
        .unwrap();
    let output = Book::from_bytes(out.get_ref(), Format::Kfx).unwrap();
    output.resolve_links().unwrap();
    (output, warnings)
}

fn target_chapter(target: &AnchorTarget) -> ChapterId {
    match target {
        AnchorTarget::Internal(node) => node.chapter,
        AnchorTarget::Chapter(chapter) => *chapter,
        AnchorTarget::External(url) => panic!("unexpected external link {url}"),
    }
}

#[test]
fn body_id_is_kept_for_contents_and_cross_chapter_links() {
    let mut second = Doc::new(
        "second.xhtml",
        "Crossing",
        "<h1>Crossing</h1><p>A cedar footbridge.</p>",
    );
    second.body_id = Some("start".into());
    let source = EpubBuilder::new("Document 01")
        .doc(Doc::new(
            "first.xhtml",
            "Introduction",
            r#"<h1>Introduction</h1><p><a href="second.xhtml#start">Jump to crossing</a></p>"#,
        ))
        .doc(second)
        .nav(vec![
            Nav::new("Introduction", "first.xhtml"),
            Nav::new("Crossing", "second.xhtml#start"),
        ])
        .book();
    let (output, warnings) = export(&source);
    assert!(warnings.is_empty(), "{warnings:?}");
    let crossing = output
        .toc()
        .iter()
        .find(|entry| entry.title == "Crossing")
        .unwrap();
    assert_eq!(
        target_chapter(crossing.target.as_ref().unwrap()),
        ChapterId(1)
    );
    let resolved = output.resolve_links().unwrap();
    let links: Vec<_> = resolved.iter().collect();
    assert_eq!(links.len(), 1);
    assert_eq!(target_chapter(links[0].1), ChapterId(1));
}

fn broken_link_book() -> EpubBuilder {
    EpubBuilder::new("Document 02")
        .doc(Doc::new("first.xhtml", "First",
            r##"<h1>First</h1><p><a href="#note">Read the note in this section</a>.</p><p id="note">The first note.</p>"##))
        .doc(Doc::new("second.xhtml", "Second",
            r##"<h1>Second</h1><p><a href="#note"><em>The missing note’s label stays here</em></a>.</p>
               <p><a href="https://example.com/">External reference</a>.</p>"##))
        .nav(vec![Nav::new("First", "first.xhtml"), Nav::new("Second", "second.xhtml")])
}

#[test]
fn missing_target_loses_only_its_link_and_reports_its_source() {
    let (output, warnings) = export(&broken_link_book().book());
    assert_eq!(warnings.len(), 1, "{warnings:?}");
    assert!(warnings[0].contains("second.xhtml") && warnings[0].contains("#note"));

    let first = output.load_chapter_cached(ChapterId(0)).unwrap();
    let second = output.load_chapter_cached(ChapterId(1)).unwrap();
    assert!(
        second
            .text_buffer()
            .contains("The missing note’s label stays here")
    );
    assert_eq!(
        first
            .iter_dfs()
            .filter(|&id| first.semantics.href(id).is_some())
            .count(),
        1
    );
    assert_eq!(
        second
            .iter_dfs()
            .filter(|&id| second.semantics.href(id).is_some())
            .count(),
        1
    );
    let links = output.resolve_links().unwrap();
    assert!(
        links
            .iter()
            .any(|(source, target)| source.chapter == ChapterId(0)
                && target_chapter(target) == ChapterId(0))
    );
    assert!(
        links
            .iter()
            .any(|(source, target)| source.chapter == ChapterId(1)
                && matches!(target, AnchorTarget::External(url) if url == "https://example.com/"))
    );
    assert!(links.broken_links().is_empty());
}

#[cfg(feature = "cli")]
#[test]
fn quiet_cli_still_reports_links_removed() {
    let dir = tempfile::tempdir().unwrap();
    let input = dir.path().join("notes.epub");
    let output = dir.path().join("notes.kfx");
    std::fs::write(&input, broken_link_book().build()).unwrap();
    let run = std::process::Command::new(env!("CARGO_BIN_EXE_boko"))
        .args(["convert", "--quiet"])
        .arg(input)
        .arg(&output)
        .output()
        .unwrap();
    assert!(run.status.success(), "{:?}", run.stderr);
    let warnings = String::from_utf8(run.stderr).unwrap();
    assert!(
        warnings.contains("warning: unresolved KFX link removed:")
            && warnings.contains("second.xhtml")
    );
    assert!(Book::open(output).is_ok());
}

#[test]
fn late_illustration_keeps_its_contents_entry_without_becoming_the_cover() {
    let source = EpubBuilder::new("Document 03")
        .doc(Doc::new(
            "first.xhtml",
            "Introduction",
            "<h1>Introduction</h1><p>Paragraph 01.</p>",
        ))
        .doc(Doc::new(
            "plate.xhtml",
            "Plate",
            r#"<img src="images/bridge.png" alt="Map of the bridge"/>"#,
        ))
        .image("images/bridge.png", tiny_png())
        .nav(vec![
            Nav::new("Introduction", "first.xhtml"),
            Nav::new("Plate", "plate.xhtml"),
        ])
        .book();
    let (output, warnings) = export(&source);
    assert!(warnings.is_empty(), "{warnings:?}");
    assert!(
        !output
            .landmarks()
            .iter()
            .any(|landmark| landmark.landmark_type == LandmarkType::Cover)
    );
    let plate = output
        .toc()
        .iter()
        .find(|entry| entry.title == "Plate")
        .unwrap();
    assert_eq!(target_chapter(plate.target.as_ref().unwrap()), ChapterId(1));
    let page = output.load_chapter_cached(ChapterId(1)).unwrap();
    assert!(
        page.iter_dfs()
            .any(|id| page.node(id).unwrap().role == Role::Image)
    );
}

#[test]
fn declared_cover_remains_linkable_and_separate_from_the_opening() {
    let source = EpubBuilder::new("Document 04")
        .without_landmarks()
        .doc(Doc::new(
            "cover.xhtml",
            "Cover",
            r#"<img id="jacket" src="images/cover.png" alt="Cover"/>"#,
        ))
        .doc(Doc::new(
            "first.xhtml",
            "Introduction",
            r#"<h1>Introduction</h1><p><a href="cover.xhtml#jacket">See cover</a>.</p>"#,
        ))
        .cover_png()
        .nav(vec![
            Nav::new("Cover", "cover.xhtml#jacket"),
            Nav::new("Introduction", "first.xhtml"),
        ])
        .book();
    let (output, warnings) = export(&source);
    assert!(warnings.is_empty(), "{warnings:?}");
    let cover = output
        .landmarks()
        .iter()
        .find(|entry| entry.landmark_type == LandmarkType::Cover)
        .unwrap();
    let start = output
        .landmarks()
        .iter()
        .find(|entry| entry.landmark_type == LandmarkType::StartReading)
        .unwrap();
    assert_ne!(start.href, cover.href);
    assert_eq!(start.label, "Introduction");
    let cover_entry = output
        .toc()
        .iter()
        .find(|entry| entry.title == "Cover")
        .unwrap();
    assert_eq!(
        target_chapter(cover_entry.target.as_ref().unwrap()),
        ChapterId(0)
    );
    assert!(
        output
            .resolve_links()
            .unwrap()
            .iter()
            .any(|(node, target)| {
                node.chapter == ChapterId(1) && target_chapter(target) == ChapterId(0)
            })
    );
}

#[test]
fn opening_skips_blank_and_copyright_pages_when_there_is_no_landmark() {
    let source = EpubBuilder::new("Document 05")
        .without_landmarks()
        .doc(Doc::new("blank.xhtml", "Blank", "<p> </p>"))
        .doc(Doc::new(
            "copyright.xhtml",
            "Copyright",
            "<h1>Copyright</h1><p>All rights reserved.</p>",
        ))
        .doc(Doc::new(
            "first.xhtml",
            "Introduction",
            "<h1 id=\"intro\">Introduction</h1><p>The main text begins here.</p>",
        ))
        .nav(vec![
            Nav::new("Copyright", "copyright.xhtml"),
            Nav::new("Introduction", "first.xhtml#intro"),
        ])
        .book();
    assert!(source.landmarks().is_empty());
    let (output, _) = export(&source);
    let start = output
        .landmarks()
        .iter()
        .find(|entry| entry.landmark_type == LandmarkType::StartReading)
        .unwrap();
    let intro = output
        .toc()
        .iter()
        .find(|entry| entry.title == "Introduction")
        .unwrap();
    assert_eq!(start.label, "Introduction");
    assert_eq!(start.href, intro.href);
}

#[cfg(feature = "cli")]
#[test]
fn resolved_dump_skips_raw_images_and_keeps_link_positions() {
    let dir = tempfile::tempdir().unwrap();
    let path = dir.path().join("illustrated.kfx");
    let book = EpubBuilder::new("Document 04")
        .doc(Doc::new(
            "first.xhtml",
            "First",
            r##"<p><a href="second.xhtml#note">See note</a></p><img src="images/mark.png" alt="Mark"/>"##,
        ))
        .doc(Doc::new("second.xhtml","Notes",r#"<p id="note">Note text</p>"#))
        .image("images/mark.png", tiny_png())
        .nav(vec![Nav::new("First","first.xhtml"),Nav::new("Notes","second.xhtml")])
        .book();
    let mut bytes = Cursor::new(Vec::new());
    KfxExporter::new()
        .export_with_warnings(&book, &mut bytes)
        .unwrap();
    std::fs::write(&path, bytes.into_inner()).unwrap();
    let result = std::process::Command::new(env!("CARGO_BIN_EXE_boko"))
        .arg("kfx-dump")
        .arg(&path)
        .arg("-r")
        .output()
        .unwrap();
    let log = String::from_utf8_lossy(&result.stderr);
    assert!(result.status.success(), "{log}");
    assert!(log.contains("Raw payload skipped"));
    let dump = String::from_utf8_lossy(&result.stdout);
    assert!(
        dump.contains("anchor_name:") && dump.contains("link_to:") && dump.contains("position:")
    );
}
