#include <GUIConstantsEx.au3>
#include <MsgBoxConstants.au3>
#include <GUIListView.au3>
#include <Array.au3>
#include <File.au3>


$IPAddress = "172.22.119.255"; This is the broadcast address !
$MACAddress = "D8CB8ABB07FF"

Global $rArrayCSV_MAC
Global $Salle = "CDI_lycee.csv"
;Global $UserName = '\\TLPU048\remymichel.laine'
Global $UserName = 'TLPU048\remymichel.laine'
Global $PasswordName = 'Ake1324856970*'
Global $Chem_app_a_deployer ="\\TLPU048-APP22\Logiciels\WAPT\waptsetup.exe /VERYSILENT"
;Global $Chem_app_a_deployer ="\\TLPU048-APPLIS\Logiciels\WAPT\waptagent.exe"
Global $Erreur_de_deploy
Global $cmd

Lecture_CSV_MAC($Salle)

;DemarragePC()
;Desinstall()
;Deploy()
Config()
;Extinction_poste()

MsgBox($MB_SYSTEMMODAL, "Résultat de la macro de déploiement", $Erreur_de_deploy & " erreurs dans le déploiement de " & @CRLF & $Chem_app_a_deployer)

; ===================================================================
; Functions
; ===================================================================

Func Extinction_poste()
	ConsoleWrite("********** Début de l'arrêt des PC **********" & @CRLF)
	ProcessWaitClose($cmd)
	ConsoleWrite("Attente de la fin de l'install")
	sleep(30000)
	for $i=1 to $rArrayCSV_MAC[0][0] step 1
		$Nom_PC = $rArrayCSV_MAC[$i][0]
		Local $cmd1 = Run (@ComSpec & " /k psloggedon.exe  \\" & $Nom_PC & " -accepteula", "", "", $STDERR_CHILD + $STDOUT_CHILD )
 		ProcessWaitClose($cmd1)
		Local $sOutput = StdoutRead($cmd1)
		Local $aArray = StringSplit(StringTrimRight(StringStripCR($sOutput), StringLen(@CRLF)), @CRLF)
		Local $LoggedOn = $aArray[7]
		if $LoggedOn="" Then
			Local $cmd = Run (@ComSpec & " /k psshutdown.exe \\" & $Nom_PC & " -u " & $UserName & " -p " & $PasswordName & " -f -s -accepteula", "", "", $STDERR_CHILD + $STDOUT_CHILD )
			ConsoleWrite("Extinction de " & $Nom_PC & " ")
			while Ping($Nom_PC, 1000) > 0
				sleep(2000)
				ConsoleWrite(".")
			WEnd
				ConsoleWrite(" éteint ! " & @CRLF)
		Else
			consolewrite ($LoggedOn & " ... connecté sur " & $Nom_PC & " ... abandon de l'extinction du poste." & @CRLF)
		EndIf
	next
EndFunc

Func Desinstall()

	ConsoleWrite("********** Début de Deploy **********" & @CRLF)
	$Erreur_de_deploy=0
	for $i=1 to $rArrayCSV_MAC[0][0] step 1
		 $Nom_PC = $rArrayCSV_MAC[$i][0]
		 $res =""
 		;Local $iPID = Run(@ComSpec & " /k " & "PsExec64.exe -i -c -f -h -n 20000 -realtime \\" & $Nom_PC &  " -u " & $UserName & " -p " & $PasswordName & " " & "C:\progra~2\wapt\unins000.exe /VERYSILENT /purge_wapt_dir=1", "", @SW_SHOW )
		Local $iPID = Run(@ComSpec & " /k " & "PsExec64.exe -i -h -n 20000 -realtime \\" & $Nom_PC &  " -u " & $UserName & " -p " & $PasswordName & " " & "C:\progra~2\wapt\unins000.exe /VERYSILENT /purge_wapt_dir=1", "", @SW_SHOW )
		 
		 ConsoleWrite($Nom_PC & " : PID local de la commande psexec.exe d'installation de WAPT : " & $iPID & @CRLF)
		 ConsoleWrite($Nom_PC & " : STDERR_CHILD : " & $STDERR_CHILD & " STDOUT_CHILD : " & $STDOUT_CHILD) 
	next
	ConsoleWrite("Fin de Désinstall" & @CRLF)

EndFunc

Func Deploy()

	ConsoleWrite("********** Début de la désinstallation du client **********" & @CRLF)
	$Erreur_de_deploy=0
	for $i=1 to $rArrayCSV_MAC[0][0] step 1
		 $Nom_PC = $rArrayCSV_MAC[$i][0]
		 $res =""
 		 ;Local $cmd = Run (@ComSpec & ' /k ' & "Install à distance\PsExec.exe \\" & $Nom_PC & " -u " & $UserName & " -p " & $PasswordName & " -s -c -f -d " & $Chem_app_a_deployer & " /accepteula > C:\autoit.log", "", "", $STDERR_CHILD + $STDOUT_CHILD )
		 ;Local $cmd = Run ("PsExec.exe \\" & $Nom_PC & " -u " & $UserName & " -p " & $PasswordName & " -s -c -f -d " & $Chem_app_a_deployer & " /accepteula > C:\autoit.log", "", @SW_MAXIMIZE, $STDERR_CHILD + $STDOUT_CHILD )
		 ;Local $cmd = Run (@ComSpec & ' /k ' & "\\TLPU048AD.TLPU048.ETAB.LOCAL\professeurs\remymichel.laine\Mes documents\20202021\PRT\Install à distance\PsExec.exe \\" & $Nom_PC & " -u " & $UserName & " -p " & $PasswordName & " -s -c -f -d " & $Chem_app_a_deployer & " /accepteula > C:\autoit.log", "", "", $STDERR_CHILD + $STDOUT_CHILD )
		 ;Run(@ComSpec & " /k " & 'PsExec.exe -s \\ ' & $Nom_PC &  ' -u '& $UserName & '-p ' & $PasswordName & $Chem_app_a_deployer & ' > C:\autoit.log', "\\TLPU048AD.TLPU048.ETAB.LOCAL\professeurs\remymichel.laine\Mes documents\20202021\PRT\Install à distance\", @SW_SHOW)
		 ;Run(@ComSpec & " /k " & "PsExec.exe -c -f \\" & $Nom_PC &  " -u " & $UserName & " -p " & $PasswordName & " " & $Chem_app_a_deployer & " /accepteula", "", @SW_SHOW)
		Local $iPID = Run(@ComSpec & " /k " & "PsExec64.exe -i -c -f -h -n 20000 -realtime \\" & $Nom_PC &  " -u " & $UserName & " -p " & $PasswordName & " " & $Chem_app_a_deployer & " /accepteula", "", @SW_SHOW )
	
		;Local $cmd = Run(@ComSpec & " /k " & "PsExec.exe -c -f \\" & $Nom_PC & " " & $Chem_app_a_deployer & " /accepteula", "", @SW_SHOW)
		 
		 ConsoleWrite($Nom_PC & " : PID local de la commande psexec.exe d'installation de WAPT : " & $iPID & @CRLF)
		 ConsoleWrite($Nom_PC & " : STDERR_CHILD : " & $STDERR_CHILD & " STDOUT_CHILD : " & $STDOUT_CHILD) 
		 
		; Do
		;	;Local $sOutput = ConsoleRead()
		;	Local $sOutput = StdoutRead($iPID)
		;	;$res = StderrRead($cmd)
		;	ConsoleWrite($sOutput & @CRLF)
		;	Sleep(1000)
		;Until $sOutput<>""
		 
		
		 
		 ;If StringInStr($res, "with error code 0") OR StringInStr($res, "with process ID") Then
		;		ConsoleWrite($Nom_PC & " : OK !" & @CRLF & @CRLF)
		; Else
	;			ConsoleWrite($Nom_PC & " : Not OK !" & @CRLF & @CRLF)
		;		$Erreur_de_deploy=$Erreur_de_deploy+1
		; EndIf
	next
	ConsoleWrite("Fin de Deploy" & @CRLF)

EndFunc

Func Config()

	ConsoleWrite("********** Début de la config du client**********" & @CRLF)
	$Erreur_de_deploy=0
	for $i=1 to $rArrayCSV_MAC[0][0] step 1
		 $Nom_PC = $rArrayCSV_MAC[$i][0]
		 $res =""
 		Local $iPID = Run(@ComSpec & " /k " & "PsExec64.exe -i -h -n 20000 -realtime \\" & $Nom_PC &  " -u " & $UserName & " -p " & $PasswordName & " " & "C:\progra~2\wapt\wapt-get reset-config-from-url https://a003-labo/wapt/conf.d/default_70da88846f9dffe98bb594966cfe52ffd236345b7da4c2d4fd038c2799df5de3.json", "", @SW_SHOW )
		 
		 ConsoleWrite($Nom_PC & " : PID local de la commande psexec.exe d'installation de WAPT : " & $iPID & @CRLF)
		 ConsoleWrite($Nom_PC & " : STDERR_CHILD : " & $STDERR_CHILD & " STDOUT_CHILD : " & $STDOUT_CHILD) 
	next
	ConsoleWrite("Fin de Config" & @CRLF)

EndFunc

Func Lecture_CSV_MAC($fichier_MAC)
	; Passer le fichier à lire en argument $fichier_MAC
	; Génère un tableau de 2 colonnes 1 colonne avec le nom du PC, la deuxième avec l'adresse MAC
	ConsoleWrite("********** Début de Lecture_CSV_MAC **********" & @CRLF)
	Global $ArrayCSV_MAC = _FileReadToArray($fichier_MAC, $rArrayCSV_MAC, Default,',')
	ConsoleWrite( $ArrayCSV_MAC & ' - ' & 'error = ' & @error  & @CRLF)
	; Nettoyage du tableau pour enlever les : de l'adresse MAC
	for $i=1 to $rArrayCSV_MAC[0][0] step 1
		;msgbox(0,"avant",$rArrayCSV_MAC[$i][1])
		$rArrayCSV_MAC[$i][1] = StringReplace ($rArrayCSV_MAC[$i][1] , ":" , "")
		;msgbox(0,"apres",$rArrayCSV_MAC[$i][1])
	next
	ConsoleWrite("Fin de Lecture_CSV_MAC" & @CRLF)
EndFunc

Func DemarragePC()
	ConsoleWrite("********** Début de DemarragePC **********" & @CRLF)
	for $i=1 to $rArrayCSV_MAC[0][0] step 1
		$MACAddress = $rArrayCSV_MAC[$i][1]
		UDPStartUp()
		$connexion = UDPOpen($IPAddress, 7)
		$res = UDPSend($connexion, GenerateMagicPacket($MACAddress))
		ConsoleWrite($res)
		UDPCloseSocket($connexion)
		UDPShutdown()
	next
	ConsoleWrite("Attend que les PC se reveillent" & @CRLF)
	for $i=1 to $rArrayCSV_MAC[0][0] step 1
		$Nom_PC = $rArrayCSV_MAC[$i][0]
		ConsoleWrite("Allumage de " & $Nom_PC & " ")
			local $t=0
			while Ping($Nom_PC, 1000) = 0 and $t<60
				$t=$t+1
				sleep(2000)
				ConsoleWrite(".")
			WEnd
			if $t<60 then
				ConsoleWrite(" allumé ! " & @CRLF)
			Else
				ConsoleWrite(" ne répond pas ! " & @CRLF)
				EndIf
	next
	ConsoleWrite("Fin de DemarragePC" & @CRLF)
	sleep(10000)
	ConsoleWrite("Attente de 10s")
EndFunc


; This function convert a MAC Address Byte (e.g. "1f") to a char
Func HexToChar($strHex)

    Return Chr(Dec($strHex))

EndFunc

; This function generate the "Magic Packet"
Func GenerateMagicPacket($strMACAddress)

    $MagicPacket = ""
    $MACData = ""

    For $p = 1 To 11 Step 2
        $MACData = $MACData & HexToChar(StringMid($strMACAddress, $p, 2))
    Next

    For $p = 1 To 6
        $MagicPacket = HexToChar("ff") & $MagicPacket
    Next

    For $p = 1 To 16
        $MagicPacket = $MagicPacket & $MACData
    Next

    Return $MagicPacket

EndFunc