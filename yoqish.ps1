# Botni fonda yoqadi. Windows har daqiqada tekshiradi: bot o'chgan bo'lsa, qayta yoqadi.
$ErrorActionPreference = 'Stop'
$nomi = 'MusiqaBot'
$python = Join-Path $PSScriptRoot '.venv\Scripts\pythonw.exe'

$amal = New-ScheduledTaskAction -Execute "`"$python`"" -Argument 'bot.py' -WorkingDirectory $PSScriptRoot
$vaqt = New-ScheduledTaskTrigger -Once -At (Get-Date) -RepetitionInterval (New-TimeSpan -Minutes 1)
$sozlama = New-ScheduledTaskSettingsSet -MultipleInstances IgnoreNew -StartWhenAvailable `
    -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -ExecutionTimeLimit ([TimeSpan]::Zero)

Register-ScheduledTask -TaskName $nomi -Action $amal -Trigger $vaqt -Settings $sozlama -Force | Out-Null
Start-ScheduledTask -TaskName $nomi
Write-Output 'Bot yoqildi.'
