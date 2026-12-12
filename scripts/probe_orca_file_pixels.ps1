param([Parameter(Mandatory = $true)][string]$Image, [ValidateSet("Files","Quota")][string]$Mode="Files")
$ErrorActionPreference = 'Stop'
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
function Wait-Result($Operation, $ResultType, [int]$TimeoutCode) {
  $task = $asTask.MakeGenericMethod($ResultType).Invoke($null, @($Operation))
  if (!$task.Wait(5000)) { exit $TimeoutCode }
  $task.Result
}
$engine = [Windows.Media.Ocr.OcrEngine]::TryCreateFromLanguage(
  [Windows.Globalization.Language]::new('en-US'))
if ($null -eq $engine) { exit 3 }
$file = Wait-Result ([Windows.Storage.StorageFile]::GetFileFromPathAsync($Image)) ([Windows.Storage.StorageFile]) 10
$stream = Wait-Result ($file.OpenAsync([Windows.Storage.FileAccessMode]::Read)) ([Windows.Storage.Streams.IRandomAccessStream]) 11
try {
  $decoder = Wait-Result ([Windows.Graphics.Imaging.BitmapDecoder]::CreateAsync($stream)) ([Windows.Graphics.Imaging.BitmapDecoder]) 12
  if ([Math]::Max($decoder.PixelWidth,$decoder.PixelHeight) -gt [Windows.Media.Ocr.OcrEngine]::MaxImageDimension) { exit 4 }
  $bitmap = Wait-Result ($decoder.GetSoftwareBitmapAsync([Windows.Graphics.Imaging.BitmapPixelFormat]::Bgra8, [Windows.Graphics.Imaging.BitmapAlphaMode]::Ignore)) ([Windows.Graphics.Imaging.SoftwareBitmap]) 13
  try {
    $result = Wait-Result ($engine.RecognizeAsync($bitmap)) ([Windows.Media.Ocr.OcrResult]) 14
    # WinRT logical lines can split two count labels on the same visual row.
    # Sort by the word rectangles before emitting the bounded fixture readback.
    $words = @(
      foreach ($line in $result.Lines) {
        foreach ($word in $line.Words) {
          $box = $word.BoundingRect
          if ($box.Width -gt 0 -and $box.Height -gt 0) {
            [pscustomobject]@{ X = $box.X; Center = $box.Y + $box.Height / 2; Height = $box.Height; Text = $word.Text }
          }
        }
      }
    )
    if ($words.Count -gt 1000) { exit 5 }
    $rows = [System.Collections.Generic.List[object]]::new()
    foreach ($word in ($words | Sort-Object -Property Center,X)) {
      $row = $null
      if ($rows.Count -gt 0) { $row = $rows[$rows.Count - 1] }
      if ($null -eq $row -or ($word.Center - $row.Center) -gt [Math]::Min($word.Height, $row.Height) * 0.45) {
        $row = [pscustomobject]@{ Center = $word.Center; Height = $word.Height; Words = [System.Collections.Generic.List[object]]::new() }
        $rows.Add($row)
      }
      $row.Words.Add($word)
    }
    # Output only synthetic tokens and count-label lines, never a full transcription.
    foreach ($row in $rows) {
      $text = (($row.Words | Sort-Object -Property X | ForEach-Object { $_.Text }) -join ' ').ToUpperInvariant()
      if ($Mode -ceq 'Quota') {
        # Emit only whole, exact fixture result rows, not model input echoes.
        if ($text -cmatch '^MODEL\s*:\s*((?:UN)?SUPPORTED)\s*-\s*FIXTURE\s*-\s*MODEL$') {
          [Console]::WriteLine('MODEL: ' + $Matches[1] + '-FIXTURE-MODEL')
        } else {
          # These fixed public UI labels are diagnostics, not successful results.
          $folded = ((($text.Normalize([Text.NormalizationForm]::FormD) -replace '\p{Mn}', '') -replace '\u0110','D') -replace '\s+',' ').Trim()
          if ($folded -cmatch '^GIAO DIEN DA NHAN YEU CAU XEM TRUOC CHO MODEL\s*:\s*((?:UN)?SUPPORTED)\s*-\s*FIXTURE\s*-\s*MODEL$') {
            [Console]::WriteLine('ACK: ' + $Matches[1] + '-FIXTURE-MODEL')
          } elseif ($folded -cmatch '^HOST CHUA CAU HINH CHINH SACH TAI KHOAN\.?$') {
            [Console]::WriteLine('BLOCK: POLICY_UNCONFIGURED')
          } elseif ($folded -cmatch '^KHONG DOC DUOC CHINH SACH RIENG CUA HOST\.?$') {
            [Console]::WriteLine('BLOCK: QUOTA_POLICY_UNAVAILABLE')
          } elseif ($folded -cmatch '^KHONG DOC DUOC QUOTA DA LUU\.?$') {
            [Console]::WriteLine('BLOCK: QUOTA_STORE_UNAVAILABLE')
          } elseif ($folded -cmatch '^CHINH SACH DA LUU KHONG HOP LE\.?$') {
            [Console]::WriteLine('BLOCK: VALIDATION')
          } elseif ($folded -cmatch '^CHUA DOC DUOC CHINH SACH\.?$') {
            [Console]::WriteLine('BLOCK: PREVIEW_UNAVAILABLE')
          } elseif ($folded -cmatch '^CHUA NHAN DUOC KET QUA KIEM TRA MODEL\.? HAY THU DOC LAI\.?$') {
            [Console]::WriteLine('BLOCK: PREVIEW_REQUEST_UNCONFIRMED')
          }
        }
      } elseif ($text -match 'DREAMING|ALPHAMEMO|BRAVOTASK|ALPHAFILE|BRAVOFILE|SHAREDFILE|FILE\s+CHANGES|COMMIT\W') {
        [Console]::WriteLine(($text -replace '[^A-Z0-9.: ]', ' '))
      }
    }
  } finally { $bitmap.Dispose() }
} finally { $stream.Dispose() }
