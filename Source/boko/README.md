# Boko KFX writer

This directory contains the modified [Boko 0.6.0](https://github.com/zacharydenton/boko) source used by Sōta Folio. Boko is maintained upstream by Zachary Denton and contributors. Its license is [GPL-3.0-or-later](LICENSE).

Sōta Folio's modifications through 2026-12-05 preserve EPUB body anchors, report unresolved internal links, keep contents links to illustration pages, and select a readable opening when the source lacks a start-reading landmark. EPUB navigation supplies the primary contents hierarchy, and the importer retains distinct legacy NCX entries.

The bundled fallback math font is a licensed STIX-derived subset. Its notice is in [tests/fixtures/math-fonts](tests/fixtures/math-fonts/STIX-LICENSE.txt). The full STIX Two Math font used by the Windows app is in [Source/fonts](../fonts).
