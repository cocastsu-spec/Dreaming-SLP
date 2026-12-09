param([Parameter(Mandatory = $true)][string]$Image, [switch]$Calibrate)
$ErrorActionPreference = 'Stop'
if ($Calibrate) {
  # Only this separate test image, never repaint the live capture.
  Add-Type -AssemblyName System.Drawing
  $canvas = [Drawing.Bitmap]::new(560, 188)
  $painter = [Drawing.Graphics]::FromImage($canvas)
  $font = [Drawing.Font]::new('Segoe UI', 14)
  try {
    $painter.Clear([Drawing.Color]::White)
    $lines = @('Dreaming-SLP', 'BRAVOTASK', 'File Changes', 'Da commit: 0   Chua commit: 2', 'SHAREDFILE.md', 'BRAVOFILE.md')
    for ($i = 0; $i -lt $lines.Length; $i++) {
      $painter.DrawString($lines[$i], $font, [Drawing.Brushes]::Black, 16, (6 + 29 * $i))
    }
    $canvas.Save($Image, [Drawing.Imaging.ImageFormat]::Png)
  } finally {
    $font.Dispose()
    $painter.Dispose()
    $canvas.Dispose()
  }
}
# Stock Windows PowerShell bridges IAsyncOperation without installing an OCR package.
Add-Type -AssemblyName System.Runtime.WindowsRuntime
$null = [Windows.Storage.StorageFile,Windows.Storage,ContentType=WindowsRuntime]
$null = [Windows.Storage.Streams.IRandomAccessStream,Windows.Storage.Streams,ContentType=WindowsRuntime]
$null = [Windows.Graphics.Imaging.BitmapDecoder,Windows.Graphics.Imaging,ContentType=WindowsRuntime]
$null = [Windows.Graphics.Imaging.SoftwareBitmap,Windows.Graphics.Imaging,ContentType=WindowsRuntime]
$null = [Windows.Globalization.Language,Windows.Globalization,ContentType=WindowsRuntime]
$null = [Windows.Media.Ocr.OcrEngine,Windows.Media.Ocr,ContentType=WindowsRuntime]
$null = [Windows.Media.Ocr.OcrResult,Windows.Media.Ocr,ContentType=WindowsRuntime]
$asTask = [System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object {
  $_.Name -ceq 'AsTask' -and $_.IsGenericMethodDefinition -and
  $_.GetGenericArguments().Length -eq 1 -and $_.GetParameters().Length -eq 1 -and
  $_.GetParameters()[0].ParameterType.Name -ceq 'IAsyncOperation`1'
} | Select-Object -First 1
function Wait-Result($Operation, $ResultType) {
  $task = $asTask.MakeGenericMethod($ResultType).Invoke($null, @($Operation))
  if (!$task.Wait(5000)) { throw 'OCR operation timed out' }
  $task.Result
}
$engine = [Windows.Media.Ocr.OcrEngine]::TryCreateFromLanguage(
  [Windows.Globalization.Language]::new('en-US'))
if ($null -eq $engine) { exit 3 }
$file = Wait-Result ([Windows.Storage.StorageFile]::GetFileFromPathAsync($Image)) ([Windows.Storage.StorageFile])
$stream = Wait-Result ($file.OpenAsync([Windows.Storage.FileAccessMode]::Read)) ([Windows.Storage.Streams.IRandomAccessStream])
try {
  $decoder = Wait-Result ([Windows.Graphics.Imaging.BitmapDecoder]::CreateAsync($stream)) ([Windows.Graphics.Imaging.BitmapDecoder])
  if ([Math]::Max($decoder.PixelWidth,$decoder.PixelHeight) -gt [Windows.Media.Ocr.OcrEngine]::MaxImageDimension) { exit 4 }
  $bitmap = Wait-Result ($decoder.GetSoftwareBitmapAsync([Windows.Graphics.Imaging.BitmapPixelFormat]::Bgra8, [Windows.Graphics.Imaging.BitmapAlphaMode]::Ignore)) ([Windows.Graphics.Imaging.SoftwareBitmap])
  try {
    $result = Wait-Result ($engine.RecognizeAsync($bitmap)) ([Windows.Media.Ocr.OcrResult])
    # Output only synthetic tokens and count-label lines, never a full transcription.
    foreach ($line in $result.Lines) {
      $text = $line.Text.ToUpperInvariant()
      if ($text -match 'DREAMING|ALPHAMEMO|BRAVOTASK|ALPHAFILE|BRAVOFILE|SHAREDFILE|FILE\s+CHANGES|COMMIT\W') {
        [Console]::WriteLine(($text -replace '[^A-Z0-9.: ]', ' '))
      }
    }
  } finally { $bitmap.Dispose() }
} finally { $stream.Dispose() }
