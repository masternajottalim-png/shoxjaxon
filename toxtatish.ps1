# Botni to'xtatadi va avtomatik yoqilishini o'chiradi.
$nomi = 'MusiqaBot'
if (Get-ScheduledTask -TaskName $nomi -ErrorAction SilentlyContinue) {
    Stop-ScheduledTask -TaskName $nomi
    Unregister-ScheduledTask -TaskName $nomi -Confirm:$false
}
# Vazifa to'xtaganda ham qolib ketgan bot jarayoni bo'lsa, faqat o'shani yopadi
$python = Join-Path $PSScriptRoot '.venv\Scripts\pythonw.exe'
Get-CimInstance Win32_Process -Filter "Name='pythonw.exe'" |
    Where-Object { $_.CommandLine -like "*$python*bot.py*" } |
    ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }
Write-Output "Bot to'xtatildi."
