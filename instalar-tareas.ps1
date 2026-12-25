# Crea la tarea de Windows que mantiene en marcha la grabadora, sin ventana.
# La transcripcion no es automatica: se elige en la ventana al acabar cada reunion (decidido el 25/12/2026).
# Ejecutar desde esta carpeta. Para pararla de verdad: Programador de tareas, deshabilitarla y terminar su proceso.
$dir = $PSScriptRoot
$pyw = (& py -3 -c "import sys, os; print(os.path.join(os.path.dirname(sys.executable), 'pythonw.exe'))").Trim()
$set = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -StartWhenAvailable -ExecutionTimeLimit ([TimeSpan]::Zero) -MultipleInstances IgnoreNew -Priority 5
$pri = New-ScheduledTaskPrincipal -UserId "$env:USERDOMAIN\$env:USERNAME" -LogonType Interactive -RunLevel Limited
foreach ($t in @(,@("Grabadora de reuniones", $pyw, "grabadora.py --respaldo"))) {
    $act = New-ScheduledTaskAction -Execute $t[1] -Argument $t[2] -WorkingDirectory $dir
    $tr = New-ScheduledTaskTrigger -Once -At (Get-Date) -RepetitionInterval (New-TimeSpan -Minutes 1)
    Register-ScheduledTask -TaskName $t[0] -Action $act -Trigger $tr -Settings $set -Principal $pri -Force -ErrorAction Stop | Out-Null
    Start-ScheduledTask -TaskName $t[0]
}
