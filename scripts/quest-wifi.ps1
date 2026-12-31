# Switch a Quest from the USB cable to Wi-Fi, then connect it to the running Forge.
# Run with the cable plugged in, and again after the headset restarts.
. "$PSScriptRoot\_common.ps1"
if (-not (Get-Command adb -ErrorAction SilentlyContinue)) { throw 'adb was not found. Install Android Platform Tools, then open a new terminal.' }
$usb = @(& adb devices | Where-Object { $_ -match "\tdevice$" -and $_ -notmatch ':\d+\t' })
if ($usb.Count -ne 1) { throw "Expected one Quest on USB with debugging allowed, found $($usb.Count). Check the headset and 'adb devices'." }
$serial = $usb[0].Split("`t")[0]
$routes = (& adb -s $serial shell ip route) -join "`n"
if ($routes -notmatch 'wlan0[^\n]*\bsrc (\d+\.\d+\.\d+\.\d+)') { throw 'The Quest has no Wi-Fi address. Join it to the same network as this PC.' }
$ip = $Matches[1]
Invoke-Checked adb -s $serial tcpip 5555
Start-Sleep -Seconds 5
Read-Host "Unplug the cable now, then press Enter (Quest is at $ip)"
Invoke-Checked adb connect "${ip}:5555"
& adb devices
$r = Invoke-Forge POST '/api/cast/connect'
Write-Host "Connected over Wi-Fi. In the Quest browser open $($r.url)"
