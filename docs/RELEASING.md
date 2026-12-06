# Publish Sōta Folio

Create a public GitHub repository named `sota-folio` from the GitHub-ready
source folder. Include hidden files so GitHub Actions and the ignore rules
are available. Use the prepared release files for the first release.

## Release assets

Attach these files to the same tagged GitHub Release.

- **sota-folio-windows-x64.zip** for people who want to use the app.
- **sota-folio-source.zip** for people who want to build or inspect it.
- **SHA256SUMS.txt** for verifying the downloads.

Describe the platform as Windows x64. Tell readers to extract the portable ZIP
and double-click **Open Sota Folio.cmd**. The bundled app works offline for
conversion. Optional AI review sends data only with the user's permission.
The tagged release should correspond to the source used to build both ZIPs.
[Creating a GitHub Release](https://docs.github.com/en/repositories/releasing-projects-on-github/managing-releases-in-a-repository)

## Build subsequent releases

Open **Actions → Windows build → Run workflow**. Enter the tag of a release
that already has the two ZIPs attached. The workflow verifies the pair,
rebuilds the native helpers, and uploads the new ZIPs and checksums as a
workflow artifact. Download it, open the artifact ZIP, and attach the three
files inside it to the new tagged release. Publishing the release is a
separate step.

For a local rebuild, use the same pair with
[Build-Windows.ps1](DEVELOPMENT.md#rebuild-the-portable-and-source-zips).
If Python package versions or Cargo dependencies change, prepare a new
matching runtime and dependency-source set before packaging.
