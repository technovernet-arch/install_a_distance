#include <GUIConstantsEx.au3>
#include <MsgBoxConstants.au3>
#include <GUIListView.au3>
#include <Array.au3>
#include <File.au3>


$IPAddress = "172.16.255.255"; This is the broadcast address !
$MACAddress = "D8CB8ABB07FF"

Global $rArrayCSV_MAC
Global $Salle = "A003.csv"
Global $UserName = "TLPU048\remymichel.laine"
Global $PasswordName = "Ake1324856970*"
Global $Chem_app_a_deployer ="\\TLPU048-APPLIS\Logiciels\WAPT\waptagent.exe /VERYSILENT"
Global $Erreur_de_deploy
Global $cmd

Lecture_CSV_MAC($Salle)
;DemarragePC()
Deploy()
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

Func Deploy()

	ConsoleWrite("********** Début de Deploy **********" & @CRLF)
	$Erreur_de_deploy=0
	for $i=1 to $rArrayCSV_MAC[0][0] step 1
		$Nom_PC = $rArrayCSV_MAC[$i][0]
		$res =""
		;$Local $cmd1 = Run (@ComSpec & " /k PsExec.exe \\" & $Nom_PC & " -u " & $UserName & " -p " & $PasswordName & " -s sc start WAPTService", $STDERR_CHILD + $STDOUT_CHILD )
		;$res1 = StderrRead($cmd1)
		;$ConsoleWrite("Test : " & $STDOUT_CHILD)
		;if $cmd1<>0 Then
			;ConsoleWrite("Test du service : " & $cmd1 & " : WAPT non installé sur " & $Nom_PC)
		 Local $cmd = Run (@ComSpec & " /k PsExec.exe \\" & $Nom_PC & " -u " & $UserName & " -p " & $PasswordName & " -s -c -f -d " & $Chem_app_a_deployer & " /accepteula", "", "", $STDERR_CHILD + $STDOUT_CHILD )
			;Local $cmd = Run (@ComSpec & " /k psexec.exe \\" & $Nom_PC & " -u TLPU048\remymichel.laine -p Ake1324856970* -s -i -c -f -d -low \\TLPU048-APPLIS\Logiciels\WAPT\waptagent.exe /VERYSILENT -accepteula", "", "", $STDERR_CHILD + $STDOUT_CHILD )
		 ConsoleWrite("PID de la commande psexec.exe d'installation de WAPT : " & $cmd & @CRLF)
			; Résultat vide pour l'instant
			;$res = ""
			;sleep(100)
		 ; Récupération du texte de la fenêtre DOS dans $res
			;While 1
		$res = $res & StderrRead($cmd)
				;If @error Then ExitLoop
				;Wend
			ConsoleWrite("test : " & $res)
			If StringInStr($res, "with error code 0") then ; OR StringInStr($res1, "with process ID") Then
					ConsoleWrite($Nom_PC & " : OK !" & @CRLF & @CRLF)
			Else
					ConsoleWrite($Nom_PC & " : Not OK !" & @CRLF & @CRLF)
					$Erreur_de_deploy=$Erreur_de_deploy+1
			EndIf
		;Else
			;ConsoleWrite("Test du service : " & $cmd1 & " : WAPT déjà installé sur " & $Nom_PC & " : abandon de l'install"& @CRLF)
		;EndIf
	next
	ConsoleWrite("Fin de Deploy" & @CRLF)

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
		UDPCloseSocket($connexion)
		UDPShutdown()
	next
	ConsoleWrite("Attend que les PC se reveillent" & @CRLF)
	for $i=1 to $rArrayCSV_MAC[0][0] step 1
		$Nom_PC = $rArrayCSV_MAC[$i][0]
		ConsoleWrite("Allumage de " & $Nom_PC & " ")
			while Ping($Nom_PC, 1000) = 0
				sleep(2000)
				ConsoleWrite(".")
			WEnd
			ConsoleWrite(" allumé ! " & @CRLF)
	next
	ConsoleWrite("Fin de DemarragePC" & @CRLF)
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