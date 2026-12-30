param([string]$ImagePath, [string]$LanguageTag = 'zh-Hans-CN', [switch]$Worker)
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = New-Object System.Text.UTF8Encoding($false)
[Console]::InputEncoding = New-Object System.Text.UTF8Encoding($false)
$stream = $null
$bitmap = $null
try {
    Add-Type -AssemblyName System.Runtime.WindowsRuntime
    [Windows.Storage.StorageFile, Windows.Storage, ContentType=WindowsRuntime] > $null
    [Windows.Storage.Streams.IRandomAccessStream, Windows.Storage.Streams, ContentType=WindowsRuntime] > $null
    [Windows.Graphics.Imaging.BitmapDecoder, Windows.Graphics.Imaging, ContentType=WindowsRuntime] > $null
    [Windows.Graphics.Imaging.SoftwareBitmap, Windows.Graphics.Imaging, ContentType=WindowsRuntime] > $null
    [Windows.Media.Ocr.OcrEngine, Windows.Foundation, ContentType=WindowsRuntime] > $null
    [Windows.Globalization.Language, Windows.Globalization, ContentType=WindowsRuntime] > $null
    $asTask = [System.WindowsRuntimeSystemExtensions].GetMethods() | Where-Object {
        $_.Name -eq 'AsTask' -and $_.IsGenericMethod -and $_.GetGenericArguments().Count -eq 1 -and $_.GetParameters().Count -eq 1 -and $_.GetParameters()[0].ParameterType.Name -eq 'IAsyncOperation`1'
    } | Select-Object -First 1
    function Await-WinRt($Operation, [Type]$ResultType) {
        $task = $asTask.MakeGenericMethod($ResultType).Invoke($null, @($Operation))
        $task.GetAwaiter().GetResult()
    }
    $language = New-Object Windows.Globalization.Language($LanguageTag)
    $engine = [Windows.Media.Ocr.OcrEngine]::TryCreateFromLanguage($language)
    if ($null -eq $engine) { throw 'OCR_LANGUAGE_UNAVAILABLE' }
    function Invoke-OcrImage([string]$ImagePath) {
        $stream = $null
        $bitmap = $null
        try {
    $file = Await-WinRt ([Windows.Storage.StorageFile]::GetFileFromPathAsync($ImagePath)) ([Windows.Storage.StorageFile])
    $stream = Await-WinRt ($file.OpenAsync([Windows.Storage.FileAccessMode]::Read)) ([Windows.Storage.Streams.IRandomAccessStream])
    $decoder = Await-WinRt ([Windows.Graphics.Imaging.BitmapDecoder]::CreateAsync($stream)) ([Windows.Graphics.Imaging.BitmapDecoder])
    $bitmap = Await-WinRt ($decoder.GetSoftwareBitmapAsync([Windows.Graphics.Imaging.BitmapPixelFormat]::Bgra8, [Windows.Graphics.Imaging.BitmapAlphaMode]::Premultiplied)) ([Windows.Graphics.Imaging.SoftwareBitmap])
    $result = Await-WinRt ($engine.RecognizeAsync($bitmap)) ([Windows.Media.Ocr.OcrResult])
    $lines = @($result.Lines | ForEach-Object {
        $rectangles = @($_.Words | ForEach-Object { $_.BoundingRect })
        $top = ($rectangles | Measure-Object -Property Y -Minimum).Minimum
        $bottom = ($rectangles | ForEach-Object { $_.Y + $_.Height } | Measure-Object -Maximum).Maximum
        $words = @($_.Words | ForEach-Object { @{ text = $_.Text; left = $_.BoundingRect.X; width = $_.BoundingRect.Width; height = $_.BoundingRect.Height } })
        @{ text = $_.Text; top = $top; height = $bottom - $top; words = $words }
    })
    return (@{ lines = $lines; language = $engine.RecognizerLanguage.LanguageTag } | ConvertTo-Json -Compress -Depth 5)
        } finally {
            if ($null -ne $bitmap) { $bitmap.Dispose() }
            if ($null -ne $stream) { $stream.Dispose() }
        }
    }
    if ($Worker) {
        while ($null -ne ($requestLine = [Console]::ReadLine())) {
            try {
                $request = $requestLine | ConvertFrom-Json
                [Console]::WriteLine((Invoke-OcrImage $request.path))
            } catch {
                [Console]::WriteLine((@{ error = $_.Exception.Message } | ConvertTo-Json -Compress))
            }
        }
    } else {
        [Console]::WriteLine((Invoke-OcrImage $ImagePath))
    }
} catch {
    [Console]::WriteLine((@{ error = $_.Exception.Message } | ConvertTo-Json -Compress))
    exit 1
} finally {
    if ($null -ne $bitmap) { $bitmap.Dispose() }
    if ($null -ne $stream) { $stream.Dispose() }
}
