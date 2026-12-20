# Optional AI integrity review

AI integrity review helps find OCR errors, hard-to-read passages, broken sentences, and possible omissions in converted EPUBs. You can compare doubtful text with the original PDF and decide which changes to apply. Conversion, inspection, and export work locally without this feature.

## Set up a review

1. Save an EPUB first. Select its source PDF on **Convert** and choose **AI check (optional)**, or open [Read](images/sota-folio-read.png) and choose **Set up AI check**. Choose the converted EPUB and the exact original PDF if available.
2. Use **Inspect locally** to estimate the number of text chunks. Set a request cap that leaves room to check doubtful passages against the PDF.
3. Enter your OpenAI API key in the masked field. Choose a model available to that key that supports image inputs and structured responses for source checks.
4. Review the transmission permission before starting. The app asks again for a new review, a continuation, or an explicit recheck.

PDF conversions record source page references and OCR line positions in the EPUB. The app uses this map when the PDF checksum matches. With a different PDF, it falls back to text matching or approximate page locations. You can correct a page number and examine the rendered page before approving an edit.

## Review and save

The app first screens passages in context. It then checks selected findings against PDF pages and enlarged crops where it can locate the relevant line. Review the exact text and proposed replacement. Use a source image to check names, numbers, formulas, or doubtful corrections.

Only approved text spans are applied. The app protects links and markup and flags layout problems, missing passages, and table issues for manual review. Saving creates a separate EPUB and checks both source hashes first. Keep the source PDF at its original location until you save. If it has moved, restore the same file before saving. You can reopen a saved review and continue from unfinished work.

## What is sent and stored

- **API requests.** With permission, the app sends relevant EPUB text and selected PDF images to OpenAI. Usage may incur charges. Requests use `store=false`. Check the provider’s policies for how it handles submitted data.
- **API key.** By default the key stays in memory for the review window. If you choose **Remember this key on this computer**, Windows DPAPI encrypts it under the current Windows account. **Forget saved key** removes the saved value.
- **Local review folder.** Saved reports can contain the full extracted text, quoted passages, and rendered PDF pages. Store them privately and keep the entire review folder out of Git.

[OpenAI image input guidance](https://developers.openai.com/api/docs/guides/images-vision) · [OpenAI structured output guidance](https://developers.openai.com/api/docs/guides/structured-outputs)
