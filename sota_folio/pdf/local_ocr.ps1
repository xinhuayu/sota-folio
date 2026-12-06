param([string]$InputFolder,[string]$OutputFolder,[string]$Language)
$ErrorActionPreference = "Stop"
Add-Type -AssemblyName System.Runtime.WindowsRuntime
$null=[Windows.Storage.StorageFile,Windows.Storage,ContentType=WindowsRuntime]
$null=[Windows.Graphics.Imaging.BitmapDecoder,Windows.Graphics.Imaging,ContentType=WindowsRuntime]
$null=[Windows.Graphics.Imaging.SoftwareBitmap,Windows.Graphics.Imaging,ContentType=WindowsRuntime]
$null=[Windows.Media.Ocr.OcrEngine,Windows.Foundation,ContentType=WindowsRuntime]
$null=[Windows.Media.Ocr.OcrResult,Windows.Foundation,ContentType=WindowsRuntime]
$null=[Windows.Globalization.Language,Windows.Globalization,ContentType=WindowsRuntime]
$null=[Windows.Storage.Streams.IRandomAccessStream,Windows.Storage.Streams,ContentType=WindowsRuntime]
$toTask=[System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object { $_.Name -eq 'AsTask' -and $_.IsGenericMethod -and $_.GetParameters().Count -eq 1 -and $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1' } | Select-Object -First 1
function Resolve-Async($Operation,[Type]$ResultType) {
 $task=$toTask.MakeGenericMethod($ResultType).Invoke($null,@($Operation))
 $task.GetAwaiter().GetResult()
}
$lang=New-Object Windows.Globalization.Language $Language
$engine=[Windows.Media.Ocr.OcrEngine]::TryCreateFromLanguage($lang)
if (!$engine) { throw "Local Windows OCR language unavailable: $Language" }
New-Item -ItemType Directory -Path $OutputFolder -Force | Out-Null
foreach ($file in (Get-ChildItem -LiteralPath $InputFolder -Filter '*.png' | Sort-Object Name)) {
 $out=Join-Path $OutputFolder ($file.BaseName+'.json')
 if (Test-Path -LiteralPath $out) { continue }
 $winfile=Resolve-Async ([Windows.Storage.StorageFile]::GetFileFromPathAsync($file.FullName)) ([Windows.Storage.StorageFile])
 $stream=Resolve-Async ($winfile.OpenAsync([Windows.Storage.FileAccessMode]::Read)) ([Windows.Storage.Streams.IRandomAccessStream])
 try {
  $decoder=Resolve-Async ([Windows.Graphics.Imaging.BitmapDecoder]::CreateAsync($stream)) ([Windows.Graphics.Imaging.BitmapDecoder])
  $bmp=Resolve-Async ($decoder.GetSoftwareBitmapAsync()) ([Windows.Graphics.Imaging.SoftwareBitmap])
  try {
   $result=Resolve-Async ($engine.RecognizeAsync($bmp)) ([Windows.Media.Ocr.OcrResult])
   $rows=@(foreach ($line in $result.Lines) {
    $words=@($line.Words); if (!$words.Count) { continue }
    $x=($words | ForEach-Object {$_.BoundingRect.X} | Measure-Object -Minimum).Minimum
    $y=($words | ForEach-Object {$_.BoundingRect.Y} | Measure-Object -Minimum).Minimum
    $right=($words | ForEach-Object {$_.BoundingRect.X+$_.BoundingRect.Width} | Measure-Object -Maximum).Maximum
    $bottom=($words | ForEach-Object {$_.BoundingRect.Y+$_.BoundingRect.Height} | Measure-Object -Maximum).Maximum
    $wordBoxes=@(foreach ($word in $words) {
     $box=$word.BoundingRect
     [pscustomobject]@{text=$word.Text;x=$box.X;y=$box.Y;right=($box.X+$box.Width);bottom=($box.Y+$box.Height)}
    })
    [pscustomobject]@{text=$line.Text;x=$x;y=$y;right=$right;bottom=$bottom;words=$wordBoxes}
   })
   ConvertTo-Json -InputObject $rows -Depth 4 -Compress | Set-Content -LiteralPath $out -Encoding UTF8
  } finally {$bmp.Dispose()}
 } finally {$stream.Dispose()}
}
