# Installs the local HTML project into an initialized Lively Wallpaper library.
[CmdletBinding()]
param([switch]$Store)

$ErrorActionPreference = 'Stop'
$appData = [Environment]::GetFolderPath('LocalApplicationData')
$desktopState = Join-Path $appData 'Lively Wallpaper'
$storeState = Join-Path $appData 'Packages\12030rocksdanister.LivelyWallpaper_97hta09mmv6hy\LocalCache\Local\Lively Wallpaper'
$desktopLibrary = Join-Path $desktopState 'Library'

$state = $desktopState
if ($Store -or !(Test-Path -LiteralPath (Join-Path $desktopState 'Settings.json') -PathType Leaf)) {
    $state = $storeState
}
$settingsFile = Join-Path $state 'Settings.json'
if (!(Test-Path -LiteralPath $settingsFile -PathType Leaf)) {
    throw 'Open your installed copy of Lively Wallpaper once, then run this script again.'
}

$settings = Get-Content -Raw -LiteralPath $settingsFile | ConvertFrom-Json
$library = if ($settings.WallpaperDir) { $settings.WallpaperDir } else { Join-Path $state 'Library' }
# The Store edition can report the unpackaged path for its redirected default.
if ($state -eq $storeState -and $library -eq $desktopLibrary) {
    $library = Join-Path $storeState 'Library'
}
$wallpapers = Join-Path $library 'wallpapers'
if (!(Test-Path -LiteralPath $wallpapers -PathType Container)) {
    throw 'The configured Lively library is unavailable. Check Wallpaper Directory in Lively settings.'
}

$project = Join-Path $wallpapers 'corridor-ascii'
New-Item -ItemType Directory -Force -Path $project | Out-Null
foreach ($file in 'index.html', 'LivelyInfo.json') {
    Copy-Item -LiteralPath (Join-Path $PSScriptRoot $file) -Destination (Join-Path $project $file) -Force
}
Write-Output 'Installed Corridor ASCII. Reopen Lively Wallpaper if it was open, then select Corridor ASCII in the Library.'
