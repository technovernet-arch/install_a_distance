@echo off
rem Lance le centre de controle sans fenetre console, en administrateur :
rem la synchronisation avec le serveur WAPT utilise le certificat de l'agent WAPT de ce PC,
rem lisible seulement par les administrateurs (C:\Program Files (x86)\wapt\private).
powershell -NoProfile -WindowStyle Hidden -Command "Start-Process -FilePath 'C:\Python314\pythonw.exe' -ArgumentList '\"%~dp0centre_controle.pyw\"' -Verb RunAs"
