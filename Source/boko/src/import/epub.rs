//! EPUB format importer - handles all IO.

use std::collections::{HashMap, HashSet};
use std::path::Path;
use std::sync::{Arc, RwLock};

use zip::ZipArchive;

use crate::dom::Stylesheet;
use crate::epub::{parse_container_xml, parse_nav_landmarks, parse_nav_toc, parse_ncx, parse_opf};
use crate::import::{ChapterId, Importer, SpineEntry, resolve_path_based_href};
use crate::io::{ByteSource, ByteSourceCursor, FileSource};
use crate::model::{AnchorTarget, Chapter, GlobalNodeId, Landmark, Metadata, NodeId, TocEntry};

impl From<zip::result::ZipError> for crate::Error {
    fn from(e: zip::result::ZipError) -> Self {
        // A genuine I/O failure while reading the archive is not a malformed
        // book — preserve it (and its ErrorKind) as Error::Io. Only structural
        // ZIP problems become Malformed.
        match e {
            zip::result::ZipError::Io(io) => crate::Error::Io(io),
            other => crate::Error::Malformed {
                format: crate::Format::Epub,
                context: other.to_string(),
            },
        }
    }
}

/// EPUB format importer with random-access ZIP reading.
pub struct EpubImporter {
    /// Random-access byte source for the ZIP file.
    source: Arc<dyn ByteSource>,

    /// Cached ZIP entry locations: path -> ZipEntryLoc.
    zip_index: HashMap<String, ZipEntryLoc>,

    /// Book metadata.
    metadata: Metadata,

    /// Table of contents.
    toc: Vec<TocEntry>,

    /// Landmarks (structural navigation points).
    landmarks: Vec<Landmark>,

    /// Reading order (spine).
    spine: Vec<SpineEntry>,

    /// Maps ChapterId -> ZIP path (e.g., "OEBPS/text/ch01.xhtml").
    spine_paths: Vec<String>,

    /// All asset paths in the ZIP (archive entry names, forward slashes).
    assets: Vec<String>,

    /// Cached parsed stylesheets. Behind a lock so parallel chapter
    /// compilation ([`Importer::load_chapters`]) can share it through `&self`.
    css_cache: RwLock<HashMap<String, Arc<Stylesheet>>>,

    /// Fonts listed in META-INF/encryption.xml as obfuscated, keyed by
    /// archive path. Deobfuscated transparently in [`load_asset`].
    obfuscated_fonts: HashMap<String, FontObfuscation>,

    // --- Link resolution ---
    /// Maps path (without fragment) -> ChapterId
    path_to_chapter: HashMap<String, ChapterId>,

    /// Maps "path#id" -> GlobalNodeId for fragment resolution. Behind a lock
    /// so `index_anchors` runs through `&self` like every other access.
    anchor_map: RwLock<HashMap<String, GlobalNodeId>>,
}

#[derive(Clone, Copy)]
struct ZipEntryLoc {
    data_offset: u64,
    compressed_size: u64,
    uncompressed_size: u64,
    compression: u16, // 0 = Store, 8 = Deflate
}

impl Importer for EpubImporter {
    fn open(path: &Path) -> crate::Result<Self> {
        let file = std::fs::File::open(path)?;
        let source = Arc::new(FileSource::new(file)?);
        Self::from_source(source)
    }

    fn metadata(&self) -> &Metadata {
        &self.metadata
    }

    fn toc(&self) -> &[TocEntry] {
        &self.toc
    }

    fn landmarks(&self) -> &[Landmark] {
        &self.landmarks
    }

    fn spine(&self) -> &[SpineEntry] {
        &self.spine
    }

    fn source_id(&self, id: ChapterId) -> Option<&str> {
        self.spine_paths.get(id.0 as usize).map(|s| s.as_str())
    }

    fn load_raw(&self, id: ChapterId) -> crate::Result<Vec<u8>> {
        let path = self
            .spine_paths
            .get(id.0 as usize)
            .ok_or_else(|| crate::Error::NotFound {
                what: format!("chapter {}", id.0),
            })?;
        self.read_entry(path)
    }

    fn list_assets(&self) -> &[String] {
        &self.assets
    }

    fn load_asset(&self, path: &str) -> crate::Result<Vec<u8>> {
        let data = self.read_entry(path)?;
        if let Some(obfuscation) = self.obfuscated_fonts.get(path) {
            return Ok(deobfuscate_font(data, obfuscation));
        }
        Ok(data)
    }

    fn load_stylesheet(&self, path: &str) -> Option<Arc<Stylesheet>> {
        if let Ok(cache) = self.css_cache.read()
            && let Some(sheet) = cache.get(path)
        {
            return Some(Arc::clone(sheet));
        }
        let css_bytes = self.read_entry(path).ok()?;
        let css_str = String::from_utf8_lossy(&css_bytes);
        let sheet = Arc::new(Stylesheet::parse(&css_str));
        // Two threads may race to parse the same sheet; the first insert wins
        // so every chapter ends up sharing one Arc.
        match self.css_cache.write() {
            Ok(mut cache) => Some(Arc::clone(cache.entry(path.to_string()).or_insert(sheet))),
            Err(_) => Some(sheet),
        }
    }

    fn index_anchors(&self, chapters: &[(ChapterId, Arc<Chapter>)]) {
        let mut anchor_map = HashMap::new();

        for (chapter_id, chapter) in chapters {
            // Get the chapter's source path
            let chapter_path = match self.spine_paths.get(chapter_id.0 as usize) {
                Some(p) => p.split('#').next().unwrap_or(p),
                None => continue,
            };

            // Walk the chapter and record all nodes with IDs
            for node_id in chapter.iter_dfs() {
                if let Some(id) = chapter.semantics.id(node_id) {
                    let key = format!("{}#{}", chapter_path, id);
                    anchor_map.insert(key, GlobalNodeId::new(*chapter_id, node_id));
                }
            }
        }

        if let Ok(mut map) = self.anchor_map.write() {
            *map = anchor_map;
        }
    }

    fn resolve_href(&self, from_chapter: ChapterId, href: &str) -> Option<AnchorTarget> {
        let from_path = self.source_id(from_chapter)?;
        resolve_path_based_href(
            from_path,
            href,
            |p| self.path_to_chapter.get(p).copied(),
            |k| self.anchor_map.read().ok().and_then(|m| m.get(k).copied()),
        )
        .map(|target| match target {
            AnchorTarget::Internal(gid) if gid.node == NodeId::ROOT => {
                AnchorTarget::Chapter(gid.chapter)
            }
            target => target,
        })
    }
}

impl EpubImporter {
    /// Create an importer from a ByteSource.
    pub fn from_source(source: Arc<dyn ByteSource>) -> crate::Result<Self> {
        // 1. Scan ZIP central directory and cache entry locations
        let cursor = ByteSourceCursor::new(source.clone());
        let mut archive = ZipArchive::new(cursor)?;

        let mut zip_index = HashMap::new();
        let mut assets = Vec::new();

        for i in 0..archive.len() {
            let file = archive.by_index(i)?;
            let name = file.name()?.into_owned();

            zip_index.insert(
                name.clone(),
                ZipEntryLoc {
                    data_offset: file.data_start().unwrap(),
                    compressed_size: file.compressed_size(),
                    uncompressed_size: file.size(),
                    compression: compression_to_u16(file.compression()),
                },
            );
            // Directory entries are ZIP bookkeeping, not assets; surfacing
            // them made re-exports reference "files" like `OEBPS/images/`.
            if !name.ends_with('/') {
                assets.push(name);
            }
        }

        // 2. Find OPF path from container.xml
        let container_bytes = read_entry(&source, &zip_index, "META-INF/container.xml")?;
        let opf_path = parse_container_xml(&container_bytes)?;
        // Directory of the OPF (including trailing slash), or "" for root.
        let opf_base = match opf_path.rfind('/') {
            Some(idx) => opf_path[..=idx].to_string(),
            None => String::new(),
        };

        // 3. Parse OPF
        let opf_bytes = read_entry(&source, &zip_index, &opf_path)?;
        let hint_encoding = crate::util::extract_xml_encoding(&opf_bytes);
        let opf_str = crate::util::decode_text(&opf_bytes, hint_encoding);
        let opf = parse_opf(&opf_str)?;

        // 4. Build spine. Manifest hrefs are URLs (may be percent-encoded);
        // archive entry names are literal, so decode at this join point.
        let mut spine = Vec::new();
        let mut spine_paths = Vec::new();

        for spine_id in &opf.spine_ids {
            if let Some((href, _media_type)) = opf.manifest.get(spine_id) {
                let full_path = crate::import::resolve_relative_path(&opf_path, href);
                let size_estimate = zip_index
                    .get(&full_path)
                    .map(|loc| loc.compressed_size as usize)
                    .unwrap_or(0);

                spine.push(SpineEntry {
                    // Id by position in spine_paths, not the itemref index: a
                    // dangling idref (no manifest entry) is skipped, and using
                    // the raw index would desync every later ChapterId from
                    // its path in spine_paths.
                    id: ChapterId(spine_paths.len() as u32),
                    size_estimate,
                });
                spine_paths.push(full_path);
            }
        }

        // Resolve navigation links relative to the file that contains them.
        let nav_path = opf
            .nav_href
            .as_ref()
            .map(|href| crate::import::resolve_relative_path(&opf_path, href));
        let nav_str: Option<String> = nav_path.as_ref().and_then(|path| {
            read_entry(&source, &zip_index, path).ok().map(|nav_bytes| {
                let hint_encoding = crate::util::extract_xml_encoding(&nav_bytes);
                crate::util::decode_text(&nav_bytes, hint_encoding).into_owned()
            })
        });

        // 5. Use the EPUB 3 navigation document and retain distinct entries
        // from the legacy NCX. EPUB 2 and malformed nav documents use the NCX.
        let ncx_toc = if let Some(ncx_href) = &opf.ncx_href {
            let ncx_path = crate::import::resolve_relative_path(&opf_path, ncx_href);
            if let Ok(ncx_bytes) = read_entry(&source, &zip_index, &ncx_path) {
                let hint_encoding = crate::util::extract_xml_encoding(&ncx_bytes);
                let ncx_str = crate::util::decode_text(&ncx_bytes, hint_encoding);
                // Navigation is auxiliary: a malformed NCX degrades to an
                // empty TOC (like a missing one) instead of failing the open.
                let toc_entries = parse_ncx(&ncx_str).unwrap_or_default();
                prepend_base_to_toc(&toc_entries, &ncx_path)
            } else {
                Vec::new()
            }
        } else {
            Vec::new()
        };
        let toc = match (nav_path.as_deref(), nav_str.as_deref()) {
            (Some(path), Some(text)) => {
                let nav_toc = prepend_base_to_toc(&parse_nav_toc(text).unwrap_or_default(), path);
                reconcile_tocs(nav_toc, ncx_toc)
            }
            _ => ncx_toc,
        };

        // 6. Parse landmarks from EPUB 3 nav document
        let landmarks = match (nav_path.as_deref(), nav_str.as_deref()) {
            (Some(path), Some(text)) => {
                let mut parsed = parse_nav_landmarks(text).unwrap_or_default();
                for landmark in &mut parsed {
                    if !landmark.href.starts_with('#') && !landmark.href.is_empty() {
                        landmark.href = crate::import::resolve_relative_path(path, &landmark.href);
                    }
                }
                parsed
            }
            _ => Vec::new(),
        };

        // Build path -> ChapterId map
        let mut path_to_chapter = HashMap::new();
        for (i, path) in spine_paths.iter().enumerate() {
            // Store path without fragment
            let base_path = path.split('#').next().unwrap_or(path);
            path_to_chapter.insert(base_path.to_string(), ChapterId(i as u32));
        }

        // Resolve cover_image to an absolute (zip-relative) path so it matches
        // asset keys downstream. The OPF parser leaves it as a manifest href
        // relative to opf_base; like all manifest hrefs it may be
        // percent-encoded while asset keys are literal.
        let mut metadata = opf.metadata;
        if let Some(ref href) = metadata.cover_image
            && !href.is_empty()
        {
            metadata.cover_image = Some(crate::import::resolve_relative_path(&opf_path, href));
        }

        // Font obfuscation manifest (META-INF/encryption.xml), if any. Every
        // dc:identifier is a key candidate: the obfuscation key derives from
        // the package unique-identifier, which is not always the first (or
        // only) identifier declared.
        let obfuscated_fonts = read_entry(&source, &zip_index, "META-INF/encryption.xml")
            .map(|xml| {
                let identifiers = collect_identifiers(&opf_str);
                parse_encryption_xml(&xml, &identifiers, &opf_base)
            })
            .unwrap_or_default();

        Ok(Self {
            source,
            zip_index,
            metadata,
            toc,
            landmarks,
            spine,
            spine_paths,
            assets,
            path_to_chapter,
            anchor_map: RwLock::new(HashMap::new()),
            css_cache: RwLock::new(HashMap::new()),
            obfuscated_fonts,
        })
    }

    /// Read and decompress a ZIP entry by path.
    fn read_entry(&self, path: &str) -> crate::Result<Vec<u8>> {
        read_entry(&self.source, &self.zip_index, path)
    }
}

// ----------------------------------------------------------------------------
// ZIP IO Helpers
// ----------------------------------------------------------------------------

fn read_entry(
    source: &Arc<dyn ByteSource>,
    index: &HashMap<String, ZipEntryLoc>,
    path: &str,
) -> crate::Result<Vec<u8>> {
    let loc = index.get(path).ok_or_else(|| crate::Error::NotFound {
        what: format!("{} (in EPUB archive)", path),
    })?;

    // Read compressed data via random access
    let compressed = source.read_at(loc.data_offset, loc.compressed_size as usize)?;

    // Decompress
    match loc.compression {
        0 => Ok(compressed), // Stored
        8 => {
            // Deflate. The uncompressed size is an untrusted central-directory
            // field, so cap the output to stop decompression bombs rather than
            // trusting it (see `bounded_inflate`).
            let out = crate::util::bounded_inflate(
                &compressed,
                loc.uncompressed_size,
                crate::util::MAX_DECOMPRESSED_ENTRY,
            )?;
            Ok(out)
        }
        method => Err(crate::Error::Malformed {
            format: crate::Format::Epub,
            context: format!("unsupported compression method: {}", method),
        }),
    }
}

// ============================================================================
// Font deobfuscation (OCF §Resource Obfuscation)
// ============================================================================

/// How an asset is obfuscated: candidate XOR keys (one per identifier the
/// key could derive from) and how many leading bytes they cover.
pub(crate) struct FontObfuscation {
    candidates: Vec<Vec<u8>>,
    prefix_len: usize,
}

const IDPF_ALGORITHM: &str = "http://www.idpf.org/2008/embedding";
const ADOBE_ALGORITHM: &str = "http://ns.adobe.com/pdf/enc#RC";

/// Every dc:identifier value in the OPF. The obfuscation key derives from
/// the package unique-identifier, which is not reliably the first
/// identifier, so all of them become key candidates (validated by font
/// magic on use).
fn collect_identifiers(opf_str: &str) -> Vec<String> {
    use quick_xml::Reader;
    use quick_xml::events::Event;

    let mut reader = Reader::from_str(opf_str);
    let mut identifiers = Vec::new();
    let mut in_identifier = false;
    loop {
        match reader.read_event() {
            Ok(Event::Start(e)) if e.name().local_name().as_ref().as_bytes() == b"identifier" => {
                in_identifier = true;
            }
            Ok(Event::Text(t)) if in_identifier => {
                let text = t
                    .xml_content(quick_xml::XmlVersion::Implicit1_0)
                    .trim()
                    .to_string();
                if !text.is_empty() {
                    identifiers.push(text);
                }
            }
            Ok(Event::End(e)) if e.name().local_name().as_ref().as_bytes() == b"identifier" => {
                in_identifier = false;
            }
            Ok(Event::Eof) | Err(_) => break,
            _ => {}
        }
    }
    identifiers
}

/// Parse META-INF/encryption.xml into a path → obfuscation map.
///
/// Only the two font-obfuscation schemes are handled (IDPF and Adobe);
/// entries with other algorithms (true DRM) are ignored — those assets pass
/// through untouched, as before. Each referenced URI is indexed both as
/// written (container-root-relative per spec) and resolved against the OPF
/// directory (a common real-world deviation).
fn parse_encryption_xml(
    xml: &[u8],
    identifiers: &[String],
    opf_base: &str,
) -> HashMap<String, FontObfuscation> {
    use quick_xml::Reader;
    use quick_xml::events::Event;

    let content = String::from_utf8_lossy(xml);
    let mut reader = Reader::from_str(&content);

    let mut fonts = HashMap::new();
    let mut current_algorithm: Option<&'static str> = None;

    loop {
        match reader.read_event() {
            Ok(Event::Start(e)) | Ok(Event::Empty(e)) => {
                let name = e.name();
                let local = name.local_name();
                if local.as_ref().as_bytes() == b"EncryptionMethod" {
                    current_algorithm = e.attributes().flatten().find_map(|a| {
                        if a.key.local_name().as_ref().as_bytes() != b"Algorithm" {
                            return None;
                        }
                        let value = a.value.as_bytes();
                        match value {
                            v if v == IDPF_ALGORITHM.as_bytes() => Some(IDPF_ALGORITHM),
                            v if v == ADOBE_ALGORITHM.as_bytes() => Some(ADOBE_ALGORITHM),
                            _ => None,
                        }
                    });
                } else if local.as_ref().as_bytes() == b"CipherReference"
                    && let Some(algorithm) = current_algorithm
                    && let Some(uri) = e.attributes().flatten().find_map(|a| {
                        (a.key.local_name().as_ref().as_bytes() == b"URI")
                            .then(|| a.value.into_owned())
                    })
                {
                    // URIs may be percent-encoded; archive names are literal.
                    let path = percent_encoding::percent_decode_str(&uri)
                        .decode_utf8_lossy()
                        .to_string();
                    let (candidates, prefix_len): (Vec<Vec<u8>>, usize) = match algorithm {
                        IDPF_ALGORITHM => {
                            (identifiers.iter().map(|id| idpf_key(id)).collect(), 1040)
                        }
                        _ => (
                            identifiers.iter().filter_map(|id| adobe_key(id)).collect(),
                            1024,
                        ),
                    };
                    let candidates: Vec<Vec<u8>> =
                        candidates.into_iter().filter(|k| !k.is_empty()).collect();
                    if !candidates.is_empty() {
                        for key_path in [path.clone(), format!("{opf_base}{path}")] {
                            fonts.insert(
                                key_path,
                                FontObfuscation {
                                    candidates: candidates.clone(),
                                    prefix_len,
                                },
                            );
                        }
                    }
                }
            }
            Ok(Event::End(e)) if e.name().local_name().as_ref().as_bytes() == b"EncryptedData" => {
                current_algorithm = None;
            }
            Ok(Event::Eof) | Err(_) => break,
            _ => {}
        }
    }
    fonts
}

/// IDPF key: SHA-1 of the unique identifier with whitespace removed.
fn idpf_key(identifier: &str) -> Vec<u8> {
    let cleaned: String = identifier
        .chars()
        .filter(|c| !matches!(c, ' ' | '\t' | '\r' | '\n'))
        .collect();
    if cleaned.is_empty() {
        return Vec::new();
    }
    sha1_smol::Sha1::from(cleaned.as_bytes())
        .digest()
        .bytes()
        .to_vec()
}

/// Adobe key: the 16 bytes of the identifier's UUID (hex digits only).
fn adobe_key(identifier: &str) -> Option<Vec<u8>> {
    let hex: String = identifier
        .rsplit(':')
        .next()
        .unwrap_or(identifier)
        .chars()
        .filter(|c| c.is_ascii_hexdigit())
        .collect();
    if hex.len() != 32 {
        return None;
    }
    (0..16)
        .map(|i| u8::from_str_radix(&hex[i * 2..i * 2 + 2], 16).ok())
        .collect()
}

const FONT_MAGICS: [&[u8]; 6] = [
    &[0x00, 0x01, 0x00, 0x00], // TrueType
    b"OTTO",                   // CFF OpenType
    b"true",                   // legacy TrueType
    b"ttcf",                   // TrueType collection
    b"wOFF",
    b"wOF2",
];

/// XOR the obfuscated prefix back to plain bytes, trying each candidate key
/// until the result looks like a font. If none do, the key derives from an
/// identifier that is no longer in the OPF and the original bytes are
/// returned unchanged — no worse than before.
fn deobfuscate_font(data: Vec<u8>, obfuscation: &FontObfuscation) -> Vec<u8> {
    // Already plain? Some books list unobfuscated fonts in encryption.xml.
    if FONT_MAGICS.iter().any(|magic| data.starts_with(magic)) {
        return data;
    }
    let end = obfuscation.prefix_len.min(data.len());
    for key in &obfuscation.candidates {
        let mut attempt = data.clone();
        for (i, byte) in attempt[..end].iter_mut().enumerate() {
            *byte ^= key[i % key.len()];
        }
        if FONT_MAGICS.iter().any(|magic| attempt.starts_with(magic)) {
            return attempt;
        }
    }
    data
}

fn compression_to_u16(method: zip::CompressionMethod) -> u16 {
    match method {
        zip::CompressionMethod::Stored => 0,
        zip::CompressionMethod::Deflated => 8,
        _ => 255,
    }
}

/// Prepend base path to TOC entry hrefs (NCX/nav use relative paths).
///
/// TOC hrefs are URLs: percent-escapes are decoded here (path and fragment
/// separately) so the stored hrefs match literal archive entry names.
fn prepend_base_to_toc(entries: &[TocEntry], base: &str) -> Vec<TocEntry> {
    entries
        .iter()
        .map(|entry| {
            let href = if entry.href.is_empty() {
                entry.href.clone()
            } else if entry.href.starts_with('#') {
                crate::util::percent_decode_href(&entry.href).into_owned()
            } else {
                crate::import::resolve_relative_path(base, &entry.href)
            };
            TocEntry {
                title: entry.title.clone(),
                href,
                children: prepend_base_to_toc(&entry.children, base),
                play_order: entry.play_order,
                target: None,
            }
        })
        .collect()
}

/// Keep EPUB 3 titles and nesting for shared destinations. Insert distinct NCX
/// entries in their legacy order next to shared siblings where possible.
fn reconcile_tocs(mut nav: Vec<TocEntry>, ncx: Vec<TocEntry>) -> Vec<TocEntry> {
    if nav.is_empty() {
        return ncx;
    }

    fn collect_destinations(entries: &[TocEntry], destinations: &mut HashSet<String>) {
        for entry in entries {
            destinations.insert(entry.href.clone());
            collect_destinations(&entry.children, destinations);
        }
    }

    fn add_legacy_entries(
        entries: &mut Vec<TocEntry>,
        legacy: Vec<TocEntry>,
        destinations: &mut HashSet<String>,
    ) {
        let mut insert_at = 0;
        for mut entry in legacy {
            let children = std::mem::take(&mut entry.children);
            if let Some(index) = entries
                .iter()
                .position(|present| present.href == entry.href)
            {
                add_legacy_entries(&mut entries[index].children, children, destinations);
                insert_at = index + 1;
            } else if destinations.insert(entry.href.clone()) {
                add_legacy_entries(&mut entry.children, children, destinations);
                entries.insert(insert_at, entry);
                insert_at += 1;
            } else {
                // The NAV already places this destination at a different level.
                // Keep any genuinely new descendants without adding a duplicate.
                let mut additional = Vec::new();
                add_legacy_entries(&mut additional, children, destinations);
                let count = additional.len();
                entries.splice(insert_at..insert_at, additional);
                insert_at += count;
            }
        }
    }

    let mut destinations = HashSet::new();
    collect_destinations(&nav, &mut destinations);
    add_legacy_entries(&mut nav, ncx, &mut destinations);
    nav
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn reconciles_epub_navigation_and_legacy_contents_by_destination() {
        let mut nav = vec![
            TocEntry::new("BATNA", "../text/chapter.xhtml#first"),
            TocEntry::new("NAV-only chapter", "../text/next.xhtml"),
        ];
        nav[0]
            .children
            .push(TocEntry::new("历史事件", "../text/chapter.xhtml#second"));
        let mut ncx = vec![
            TocEntry::new("Legacy-only cover", "../text/cover.xhtml"),
            TocEntry::new("Batna", "../text/chapter.xhtml#first"),
        ];
        ncx[1]
            .children
            .push(TocEntry::new("2. 历史事件", "../text/chapter.xhtml#second"));
        ncx[1].children.push(TocEntry::new(
            "Legacy-only note",
            "../text/chapter.xhtml#note",
        ));
        let nav = prepend_base_to_toc(&nav, "OEBPS/nav/contents.xhtml");
        let ncx = prepend_base_to_toc(&ncx, "OEBPS/index/book.ncx");
        let result = reconcile_tocs(nav, ncx);
        assert_eq!(
            result
                .iter()
                .map(|entry| entry.title.as_str())
                .collect::<Vec<_>>(),
            ["Legacy-only cover", "BATNA", "NAV-only chapter"]
        );
        assert_eq!(result[1].href, "OEBPS/text/chapter.xhtml#first");
        assert_eq!(
            result[1]
                .children
                .iter()
                .map(|entry| entry.title.as_str())
                .collect::<Vec<_>>(),
            ["历史事件", "Legacy-only note"]
        );
    }

    #[test]
    fn test_prepend_base_to_toc_simple() {
        let entries = vec![
            TocEntry::new("Chapter 1", "text/ch1.xhtml"),
            TocEntry::new("Chapter 2", "text/ch2.xhtml"),
        ];

        let result = prepend_base_to_toc(&entries, "OEBPS/");

        assert_eq!(result.len(), 2);
        assert_eq!(result[0].href, "OEBPS/text/ch1.xhtml");
        assert_eq!(result[1].href, "OEBPS/text/ch2.xhtml");
    }

    #[test]
    fn test_prepend_base_to_toc_with_fragments() {
        let entries = vec![
            TocEntry::new("Section 1", "text/ch1.xhtml#section1"),
            TocEntry::new("Section 2", "text/ch1.xhtml#section2"),
        ];

        let result = prepend_base_to_toc(&entries, "epub/");

        assert_eq!(result[0].href, "epub/text/ch1.xhtml#section1");
        assert_eq!(result[1].href, "epub/text/ch1.xhtml#section2");
    }

    #[test]
    fn test_prepend_base_to_toc_preserves_anchor_only() {
        let entries = vec![
            TocEntry::new("Internal Link", "#footnote1"),
            TocEntry::new("Empty", ""),
        ];

        let result = prepend_base_to_toc(&entries, "OEBPS/");

        // Anchor-only hrefs should not be modified
        assert_eq!(result[0].href, "#footnote1");
        // Empty hrefs should not be modified
        assert_eq!(result[1].href, "");
    }

    #[test]
    fn test_prepend_base_to_toc_nested() {
        let mut parent = TocEntry::new("Part I", "text/part1.xhtml");
        parent.children = vec![
            TocEntry::new("Chapter 1", "text/ch1.xhtml"),
            TocEntry::new("Chapter 2", "text/ch2.xhtml"),
        ];
        let entries = vec![parent];

        let result = prepend_base_to_toc(&entries, "epub/");

        assert_eq!(result[0].href, "epub/text/part1.xhtml");
        assert_eq!(result[0].children.len(), 2);
        assert_eq!(result[0].children[0].href, "epub/text/ch1.xhtml");
        assert_eq!(result[0].children[1].href, "epub/text/ch2.xhtml");
    }

    #[test]
    fn test_prepend_base_to_toc_deeply_nested() {
        let grandchild = TocEntry::new("Section", "text/ch1.xhtml#sec1");
        let mut child = TocEntry::new("Chapter 1", "text/ch1.xhtml");
        child.children = vec![grandchild];
        let mut parent = TocEntry::new("Part I", "text/part1.xhtml");
        parent.children = vec![child];
        let entries = vec![parent];

        let result = prepend_base_to_toc(&entries, "content/");

        assert_eq!(result[0].href, "content/text/part1.xhtml");
        assert_eq!(result[0].children[0].href, "content/text/ch1.xhtml");
        assert_eq!(
            result[0].children[0].children[0].href,
            "content/text/ch1.xhtml#sec1"
        );
    }
}
