param([string]$TaskName = "GymBooker")
Unregister-ScheduledTask -TaskName $TaskName -Confirm:$false
Write-Host "Task '$TaskName' removed. Data in data\ is kept."
