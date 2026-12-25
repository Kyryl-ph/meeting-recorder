@echo off
rem Arranca ya la tarea de Windows que graba. Se reabre sola cada minuto si se cae.
schtasks /run /tn "Grabadora de reuniones"
