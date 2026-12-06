from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
import os,json,shutil
from sota_folio.kindle.transfer import copy_to_folder,copy_to_kindle,_io_path

def main():
 with TemporaryDirectory() as tmp:
  root=Path(tmp);docs=root/'device'/'documents';docs.mkdir(parents=True);backups=root/'computer backups';source=root/'Book.azw3';source.write_bytes(b'new content');target=docs/source.name;target.write_bytes(b'old content')
  result=copy_to_folder(source,docs,replace_existing=True,backup_folder=backups)
  assert result['kindle_replaced'] and result['kindle_verified']
  assert Path(result['kindle_backup']).read_bytes()==b'old content'
  assert target.read_bytes()==source.read_bytes() and [p.name for p in docs.iterdir()]==['Book.azw3']
  assert copy_to_folder(source,docs,replace_existing=True,backup_folder=backups)['kindle_already_present']
  assert len(list(backups.glob('*')))==1
  source.write_bytes(b'another edition')
  with patch('sota_folio.kindle.transfer.os.replace',side_effect=OSError('simulated disconnect')):
   try:copy_to_folder(source,docs,replace_existing=True,backup_folder=backups)
   except OSError:pass
   else:raise AssertionError('Failure not reported')
  assert target.read_bytes()==b'new content'
  assert [p.name for p in docs.iterdir()]==['Book.azw3']
  with patch('sota_folio.kindle.transfer.shutil.copyfileobj',side_effect=OSError('backup disk full')):
   try:copy_to_folder(source,docs,replace_existing=True,backup_folder=backups)
   except OSError:pass
   else:raise AssertionError('Backup failure not reported')
  assert target.read_bytes()==b'new content'
  try:copy_to_folder(source,docs,replace_existing=True,backup_folder=docs/'backups')
  except ValueError:pass
  else:raise AssertionError('Device backup folder accepted')
  assert source.read_bytes()==b'another edition'
  long_backup_root=root/('backup-'+('x'*180))
  result=copy_to_folder(source,docs,replace_existing=True,backup_folder=long_backup_root)
  assert _io_path(result['kindle_backup']).read_bytes()==b'new content'
  assert target.read_bytes()==source.read_bytes()
  assert len(result['kindle_backup'])>260
  assert long_backup_root.resolve().is_relative_to(root.resolve())
  shutil.rmtree(_io_path(long_backup_root))
 print('Backup-and-replace passed: permanent verified original backup, exact name, no duplicates, identical-file reuse, backup failure and simulated disconnect preserve original.')
if __name__=='__main__':main()
