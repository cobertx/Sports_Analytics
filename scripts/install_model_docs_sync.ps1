$ErrorActionPreference = 'Stop'

$root = Split-Path -Parent $PSScriptRoot
$python = Join-Path $root '.venv\Scripts\pythonw.exe'
$publisher = Join-Path $PSScriptRoot 'publish_model_docs.py'
$log = Join-Path $root 'output\pdf\strategy-docs-sync.log'
if (-not (Test-Path -LiteralPath $python -PathType Leaf)) {
    throw 'Create the project virtual environment and install requirements/requirements-docs.txt first.'
}

$taskName = 'SportsAnalyticsStrategyDocsSync'
$user = [Security.Principal.WindowsIdentity]::GetCurrent().Name
$principal = New-ScheduledTaskPrincipal -UserId $user -LogonType Interactive -RunLevel Limited
$action = New-ScheduledTaskAction -Execute $python -WorkingDirectory $root `
    -Argument ('"{0}" --drive --log "{1}"' -f $publisher, $log)
$interval = New-ScheduledTaskTrigger -Once -At ((Get-Date).AddMinutes(15)) `
    -RepetitionInterval (New-TimeSpan -Minutes 15)
$logon = New-ScheduledTaskTrigger -AtLogOn -User $user
$settings = New-ScheduledTaskSettingsSet -MultipleInstances IgnoreNew -StartWhenAvailable `
    -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -ExecutionTimeLimit (New-TimeSpan -Minutes 10)

Register-ScheduledTask -TaskName $taskName -Action $action -Principal $principal `
    -Trigger @($interval, $logon) -Settings $settings `
    -Description 'Build and mirror Sports Analytics model guides to Google Drive while the user is signed in.' -Force
Start-ScheduledTask -TaskName $taskName
