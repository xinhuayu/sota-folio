"""Clean EPUB is the shared intermediate for offline book import and export."""
from sota_folio.cancellation import checkpoint, ConversionCancelled
from pathlib import Path
import tempfile,shutil,json

def convert_book(source,destination,config=None,force=False,*,defer_report=False,progress=None):
 from sota_folio.convert.checks import preflight,save_conversion_report
 src,dest=Path(source).resolve(),Path(destination).resolve();cfg=dict(config or {})
 kfx_cleanup = src.suffix.lower()==dest.suffix.lower()=='.kfx' and cfg.get('clean_kfx_notes')
 if not kfx_cleanup and src.suffix.lower() not in {'.pdf','.epub','.mobi','.azw3','.azw','.prc','.docx','.txt','.md','.markdown','.html','.htm'}:raise ValueError('Unsupported source format. Choose PDF, EPUB, MOBI/KF8, DOCX, TXT, Markdown or HTML.')
 if cfg.get("writing_mode","auto")!="auto" and (src.suffix.lower()==".kfx" or dest.suffix.lower() not in {".epub",".kfx"}):
  raise ValueError("Choose EPUB or KFX output and a reflowable source or PDF for layout conversion.")
 if src==dest or dest.exists() and src.samefile(dest):raise ValueError('Keep the source book; choose a separate output filename.')
 if dest.suffix.lower() not in {'.epub','.azw3','.kfx','.html','.htm','.md','.markdown'}:raise ValueError('Choose EPUB, AZW3, KFX, HTML or Markdown output.')
 report={'source':str(src),'destination':str(dest),'preflight':{'issues':[]},'repairs':[]}
 try:
  checkpoint()
  if progress:progress("Checking source")
  preflight(src,cfg,report)
  if src.suffix.lower()=='.epub' and dest.suffix.lower()=='.kfx':
   from sota_folio.convert.kfx.writer import check_source_epub
   check_source_epub(src)
  checkpoint()
  with tempfile.TemporaryDirectory(prefix='folio-cleaned-') as folder:
   cleaned=Path(folder)/'cleaned.pdf'
   if cfg.pop('save_cleaned_pdf',False) and src.suffix.lower()=='.pdf':cfg['save_cleaned_pdf']=str(cleaned)
   _convert_book(src,dest,cfg,force,report,progress)
   if cleaned.is_file():save_cleaned_pdf(src,cleaned,dest.parent,report)
 except ConversionCancelled:
  raise
 except Exception as error:
  report['status']='failed'
  report['error']=str(error)
  report.pop('output',None)
  path=save_conversion_report(dest,report)
  if path:
   error.conversion_report=path
   error.add_note('Conversion report: '+path)
  raise
 report['status']=report.get('validation',{}).get('status','passed')
 if (report["content_check"]["issues"] or report.get("ocr_no_text")
     or any(row.get("kind")=="broken_link" and row.get("replacement") is None for row in report["repairs"])
     or report.get("ocr_details",{}).get("reviewed_ocr",{}).get("skipped_pages")):
  report["status"]="needs review"
 if not defer_report and (report.get('pdf_cleanup',{}).get('removed_pages') or report['preflight']['issues'] or report['repairs'] or report.get('warnings') or report.get('ocr_details')):
  path=save_conversion_report(dest,report)
  if path:report['report_path']=path
  else:report.setdefault('warnings',[]).append('The book was saved, but the conversion report could not be written.')
 return report


def save_cleaned_pdf(src,cleaned,folder,report):
 """Keep the cleaned PDF as a new file. The finished book is safe even if this fails."""
 from sota_folio.files import staged_book
 from sota_folio.pdf.cleaner.core import default_output
 try:
  # Another conversion may have saved a same-named cleaned PDF meanwhile.
  for attempt in range(3):
   target=default_output(src,folder)
   try:
    with staged_book(target,False,report.setdefault('warnings',[])) as stage:shutil.copyfile(cleaned,stage)
    break
   except FileExistsError:
    if attempt==2:raise
  report['pdf_cleanup']['cleaned_pdf']=str(target)
 except OSError as error:
  report.setdefault('warnings',[]).append(f'The book was saved, but the cleaned PDF could not be saved. {error}')


def _convert_book(src,dest,cfg,force,report,progress=None):
 from sota_folio.pdf.converter import convert
 from sota_folio.files import staged_book
 from sota_folio.convert.mobi.reader import convert_mobi
 from sota_folio.convert.documents import write_document_epub
 from sota_folio.convert.epub.cleanup import clean_epub
 from sota_folio.convert.export import export_epub
 from sota_folio.convert.kfx.writer import _index_href
 from sota_folio.convert.azw3.writer import convert_epub
 from sota_folio.kindle.cover import prepare_epub_cover
 from sota_folio.convert.epub.structure import validate_epub
 warnings=[]
 with staged_book(dest,force,warnings) as output,tempfile.TemporaryDirectory(prefix='ebook-pipeline-') as temp:
  if progress:progress("Reading PDF / OCR" if src.suffix.lower()==".pdf" else "Importing")
  work=Path(temp);raw=work/'source.epub'
  if src.suffix.lower()=='.epub':raw=src
  elif src.suffix.lower()=='.kfx':
   from sota_folio.convert.kfx.positions import repair_existing
   repair_existing(src,output,work,report)
   report.update(output=str(dest),output_bytes=output.stat().st_size,document_pipeline=True,warnings=warnings)
   checkpoint()
   return
  elif src.suffix.lower()=='.pdf':
   from sota_folio.pdf.converter import FIELDS
   report.update(convert(src,raw,{k:v for k,v in cfg.items() if k in FIELDS}))
  elif src.suffix.lower() in {'.mobi','.azw3','.azw','.prc'}:report.update(convert_mobi(src,raw,remove_watermark=False,optimize_images=cfg.get("optimize_images",True)))
  else:report.update(write_document_epub(src,raw,promotions=cfg.get('remove_watermark',True)))
  if cfg.get('equation_review') and src.suffix.lower()=='.epub' and dest.suffix.lower()=='.kfx':
   from sota_folio.convert.kfx.equations import apply_review
   raw=work/'equations.epub'
   apply_review(src,raw,cfg['equation_review'])
   report['repairs'].append({'kind':'reviewed_equations','count':len(cfg['equation_review'][1])})
  checkpoint()
  expected={}
  kept=set()
  if src.suffix.lower()=='.pdf':
   kept={''.join(s[1].split()).casefold() for s in cfg.get('keep_marks',()) if len(s)>1 and s[0]=='text'}
  if src.suffix.lower()=='.pdf' and report.get('ocr_details',{}).get('vertical_pages'):
   if cfg.get('writing_mode','auto')=='auto' and dest.suffix.lower() in {'.epub','.kfx'}:
    cfg['writing_mode']='horizontal-tb'
  # Only the Paddle author reader can inspect extra cover images. Windows
  # and digital PDFs already supplied their text to pdf_credit.
  engine = cfg.get("ocr_engine","auto")
  if src.suffix.lower()==".pdf" and engine=="auto":
   engine = report.get("ocr_details",{}).get("selected_engine","windows")
  author_images = cfg.get("ocr")!="off" and engine!="windows"
  if progress:progress("Cleaning text")
  clean=work/'clean.epub';cleaned=clean_epub(raw,clean,keep_embedded_fonts=cfg.get("keep_embedded_fonts",False),source_sections=expected,writing_mode=cfg.get("writing_mode","auto") if dest.suffix.lower() in {".epub",".kfx"} else "auto",author_ocr=author_images,simplify_chinese=cfg.get('simplify_chinese') is True,kfx=dest.suffix.lower()==".kfx",fallback_title=src.stem,portable_symbols=(dest.suffix.lower() in {'.kfx','.azw3'} or src.suffix.lower() in {'.pdf','.docx','.txt','.md','.markdown'}),reader=cfg.get('reader_formatting',True),join=cfg.get('join_broken_paragraphs',True),promotions=cfg.get('remove_watermark',True),kept=kept,marker=cfg.get('exact_watermark',''),optimize_images=src.suffix.lower()=='.epub' and cfg.get("optimize_images",True) and not cfg.get("jpeg_compatibility",False))
  totals=report.setdefault('cleanup',{})
  for key,value in cleaned.get('cleanup',{}).items():totals[key]=totals.get(key,[] if isinstance(value,list) else 0)+value
  report.setdefault('warnings',[]).extend(cleaned.get('warnings',[]))
  report['repairs'].extend(cleaned.get('repairs', []))
  if cfg.get('jpeg_compatibility',False):
   from sota_folio.convert.epub.jpeg import convert_epub_images
   jpeg_clean=work/'jpeg.epub';image_result=convert_epub_images(clean,jpeg_clean)
   clean=jpeg_clean;report['jpeg_compatibility_images']=image_result['images_converted']
   report['warnings'].extend(image_result.get('warnings',[]))
  checkpoint()
  if progress:progress("Checking EPUB")
  covered=work/'covered.epub'
  epub_cover=prepare_epub_cover(clean,covered,_index_href,preserve_artwork=True)
  checked_epub=validate_epub(covered)
  from sota_folio.convert.checks import compare_epub
  report["content_check"]=compare_epub(expected,covered,report)
  report["warnings"].extend(report["content_check"]["issues"])
  del expected
  checkpoint()
  clean=covered
  if progress:progress("Writing "+dest.suffix[1:].upper())
  if epub_cover['action']!='kept' or epub_cover.get('pages_repaired'):
   report['repairs'].append({'kind':'epub_cover',**epub_cover})
  if dest.suffix.lower()=='.epub':
   shutil.copyfile(clean,output)
   report['validation']={**checked_epub,'cover':epub_cover}
  elif dest.suffix.lower()=='.azw3':
   from sota_folio.convert.mobi._mobi.mobi_header import MobiHeader
   from sota_folio.convert.mobi._mobi.mobi_sectioner import Sectionizer

   cover_source=work/'kindle-cover.epub'
   cover=prepare_epub_cover(clean,cover_source,_index_href)
   faster=cfg.get("azw3_standard_jpegs",cfg.get("optimize_images",True))
   written=work/'written.azw3' if faster else output
   convert_epub(cover_source,written,optimize_images=False,text_compression=cfg.get('azw3_text_compression','palmdoc'))
   if faster:
    from sota_folio.convert.azw3.images import compress_azw3_images
    compress_azw3_images(written,work/'faster.azw3',standard_jpegs=True)
    shutil.copyfile(work/'faster.azw3',output)
   sections=Sectionizer(str(output))
   header=MobiHeader(sections,0)
   offsets=sections.sectionoffsets
   if (not header.isK8() or offsets[0] < 78 + 8 * sections.num_sections
       or any(a >= b for a,b in zip(offsets,offsets[1:]))):
    raise ValueError('The generated AZW3 failed its KF8 record integrity check.')
   from sota_folio.kindle.cover import verify_azw3_thumbnail
   thumb=verify_azw3_thumbnail(sections,header)
   report['validation']={'status':'passed','format':'KF8','records':sections.num_sections,'cover':cover,'thumbnail':thumb}
  elif dest.suffix.lower()=='.kfx':
   from sota_folio.convert.kfx.writer import write_kfx
   default_gray = not any(cfg.get(k) for k in ("kfx_high_quality_images","kfx_adaptive_ink","jpeg_compatibility")) and cfg.get("optimize_images",True)
   report['validation']=write_kfx(clean,output,work,keep_embedded_fonts=cfg.get("keep_embedded_fonts",False),high_quality_images=cfg.get("kfx_high_quality_images",False),grayscale=cfg.get("kfx_grayscale",default_gray),keep_color_cover=cfg.get("keep_color_cover","kfx_grayscale" not in cfg),adaptive_ink=cfg.get("kfx_adaptive_ink",False),fit_screen=cfg.get("kfx_fit_screen",False),extra_lossless=cfg.get("kfx_extra_lossless",False),standard_jpegs=cfg.get("kfx_standard_jpegs",cfg.get("optimize_images",True)))
   mode=cfg.get("writing_mode","auto")
   if mode!="auto":
    from sota_folio.convert.kfx.writer import _run
    fields=dict(line.split(":",1) for line in _run("kfx-dump","-f","document",output).splitlines() if ":" in line)
    direction="rtl" if mode=="vertical-rl" else "ltr"
    if fields.get("writing_mode","").strip()!=mode.replace("-","_") or fields.get("direction","").strip()!=direction:
     raise ValueError("Boko did not preserve the requested KFX text layout.")
    report["validation"]["writing_mode"]=mode
   report['warnings'].extend(report['validation'].get('metadata_warnings', []))
   report['warnings'].extend(report['validation'].get('image_warnings', []))
   if warning:=report['validation'].get('cover_warning'):
    report['warnings'].append(warning)
   navigation=report['validation']['navigation']
   if navigation['blank_spine_items_removed'] or navigation['contents_links_retargeted'] or navigation['opening_changed']:
    report['repairs'].append({'kind':'kfx_navigation', **navigation})
   if notice:=navigation.get('position_notice'):
    report['warnings'].append(notice)
   report['warnings'].extend(navigation['issues'])
   report['warnings'].extend(report['validation']['link_warnings'])
   omitted=report['validation']['missing_contents_entries']
   if omitted:
    preview=', '.join(omitted[:4])
    if len(omitted)>4:preview+=f' and {len(omitted)-4} more'
    report['warnings'].append('KFX contents entries omitted by the writer: '+preview)
  else:
   # Export resources next to the final filename, not inside the temporary work area.
   staged_export=dest.parent/('.export-'+output.stem+dest.suffix)
   exported=export_epub(clean,staged_export,asset_stem=dest.stem)
   try:shutil.move(str(staged_export),str(output))
   finally:staged_export.unlink(missing_ok=True)
   report['assets_folder']=exported.get('assets_folder')
   report['warnings'].extend(exported.get('warnings', []))
   report['validation']={'status':'passed','format':dest.suffix.lower(),'check':'exported from a validated EPUB'}
  # HTML and Markdown commit their companion files inside export_epub.
  if dest.suffix.lower() in {'.epub','.azw3','.kfx'}:
   checkpoint()
  cover=report.get('validation',{}).get('cover')
  if dest.suffix.lower() in {'.azw3','.kfx'} and cover and (cover['action']!='kept' or cover.get('pages_repaired')):
   report['repairs'].append({'kind':'kindle_cover',**cover})
  report['output']=str(dest);report['output_bytes']=output.stat().st_size
 report.setdefault('warnings',[]).extend(warnings)
 report['document_pipeline']=True

def main():
    import argparse

    parser = argparse.ArgumentParser(prog='python -m sota_folio.convert', description=__doc__)
    parser.add_argument('input')
    parser.add_argument('output')
    parser.add_argument('--force', action='store_true')
    parser.add_argument('--keep-embedded-fonts', action='store_true', help='Retain publisher fonts in KFX')
    parser.add_argument('--keep-reader-styles', action='store_true')
    parser.add_argument('--no-promotion-cleanup', action='store_true')
    parser.add_argument('--no-paragraph-joining', action='store_true')
    parser.add_argument("--writing-mode", choices=("auto","vertical-rl","horizontal-tb"), default="auto")
    parser.add_argument("--text-direction", choices=("auto","vertical","horizontal"), default="auto")
    parser.add_argument("--simplify-chinese", action="store_true")
    parser.add_argument("--paddle", action="store_true", help="Use local PaddleOCR on PDF scans")
    parser.add_argument("--force-ocr", action="store_true")
    parser.add_argument("--ocr-language", choices=("zh-TW","zh-Hans-CN","en-US"))
    args = parser.parse_args()
    config = {
        'writing_mode': args.writing_mode,
        'reader_formatting': not args.keep_reader_styles,
        'keep_embedded_fonts': args.keep_embedded_fonts,
        'remove_watermark': not args.no_promotion_cleanup,
        'join_broken_paragraphs': not args.no_paragraph_joining,
    }
    config.update(text_direction=args.text_direction, simplify_chinese=args.simplify_chinese)
    if args.paddle: config["ocr_engine"]="paddle"
    if args.force_ocr: config["ocr"]="force"
    if args.ocr_language: config["ocr_language"]=args.ocr_language
    print(json.dumps(convert_book(args.input, args.output, config, args.force),
                     ensure_ascii=False, indent=2))


if __name__ == '__main__':
    main()

