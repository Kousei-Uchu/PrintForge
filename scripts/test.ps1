# Run the tests. Extra arguments go to pytest, for example: scripts\test.ps1 -k slicing
. "$PSScriptRoot\_common.ps1"
Assert-Setup
& $VenvPython -m pytest @args
exit $LASTEXITCODE
