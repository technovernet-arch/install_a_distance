#RequireAdmin
#include <GUIConstantsEx.au3>
#include <WindowsConstants.au3>
#include <EditConstants.au3>
#include <ProgressConstants.au3>
#include <StaticConstants.au3>
#include <GUIEdit.au3>
#include <GUIListView.au3>
#include <MsgBoxConstants.au3>
#include <Array.au3>
#include <File.au3>

; ============================================================================
; CONFIG PAR DEFAUT
; ============================================================================

Global $IPAddress            = "172.22.119.255"
Global $Salle                = @ScriptDir & "\profs-college.csv"
Global $UserName             = 'TLPU048\remymichel.laine'
Global $PasswordName         = "A_REMPLACER"
Global $Chem_app_a_deployer  = "\\TLPU048-APP22\Logiciels\WAPT\waptsetup.exe /VERYSILENT"
Global $WaptConfigUrl        = "https://a003-labo/wapt/conf.d/default_70da88846f9dffe98bb594966cfe52ffd236345b7da4c2d4fd038c2799df5de3.json"

; ============================================================================
; MODE DEBUG CONSOLE
; ============================================================================
; $g_ShowConsole        = True  -> fenetre cmd visible
; $g_KeepConsoleOpen    = True  -> utilise /k au lieu de /c (la fenetre reste ouverte)
; $g_UseDetachForPsExec = True  -> ajoute -d a PsExec64 (mode normal, moins de charge CPU locale)
;                                 False -> pas de -d, mieux pour debug
; $g_DebugMaxHosts      = 0     -> tous les postes
;                                 1     -> seulement le premier poste du CSV
;                                 2..n  -> limite au nombre indique
;
; Pour debug PsExec :
;   ShowConsole=True
;   KeepConsoleOpen=True
;   UseDetachForPsExec=False
;   DebugMaxHosts=1
;
; Pour exploitation normale :
;   ShowConsole=False
;   KeepConsoleOpen=False
;   UseDetachForPsExec=True
;   DebugMaxHosts=0
; ============================================================================

Global $g_ShowConsole = false
Global $g_KeepConsoleOpen = False
Global $g_UseDetachForPsExec = False
Global $g_DebugMaxHosts = 0

Global $rArrayCSV_MAC
Global $g_aRowCtrlIds[1]

Global $g_TaskRunning = False
Global $g_CancelRequested = False
Global $g_TaskName = ""
Global $g_TaskStartTimer = 0

; ============================================================================
; VARIABLES GUI
; ============================================================================

Global $hGUI
Global $idInputIP, $idInputCSV, $idInputUser, $idInputPass, $idInputApp, $idInputConfigURL
Global $idBtnBrowseCSV, $idBtnLoadCSV
Global $idBtnWake, $idBtnUninstall, $idBtnDeploy, $idBtnConfig, $idBtnShutdown
Global $idBtnClearLog, $idBtnSaveLog, $idBtnCancel
Global $idListView, $hListView
Global $idEditLog
Global $idProgressBar, $idLblProgressPct, $idLblTask, $idLblCurrentPC, $idLblGlobalStatus

; ============================================================================
; GUI
; ============================================================================

_CreateGUI()
GUISetState(@SW_SHOW, $hGUI)

If FileExists($Salle) Then
    Lecture_CSV_MAC($Salle)
EndIf

While 1
    Local $nMsg = GUIGetMsg()

    Switch $nMsg
        Case $GUI_EVENT_CLOSE
            Exit

        Case $idBtnBrowseCSV
            Local $sFile = FileOpenDialog("Choisir le fichier CSV", @ScriptDir, "Fichiers CSV (*.csv)|Tous les fichiers (*.*)", 1)
            If Not @error Then GUICtrlSetData($idInputCSV, $sFile)

        Case $idBtnLoadCSV
            _ReadGUISettings()
            Lecture_CSV_MAC($Salle)

        Case $idBtnWake
            _ReadGUISettings()
            If _CheckCSVLoaded() Then DemarragePC()

        Case $idBtnUninstall
            _ReadGUISettings()
            If _CheckCSVLoaded() Then Desinstall()

        Case $idBtnDeploy
            _ReadGUISettings()
            If _CheckCSVLoaded() Then Deploy()

        Case $idBtnConfig
            _ReadGUISettings()
            If _CheckCSVLoaded() Then Config()

        Case $idBtnShutdown
            _ReadGUISettings()
            If _CheckCSVLoaded() Then Extinction_poste()

        Case $idBtnClearLog
            GUICtrlSetData($idEditLog, "")
            _Log("Journal vide.")

        Case $idBtnSaveLog
            _ExportLog()

        Case $idBtnCancel
            If $g_TaskRunning And Not $g_CancelRequested Then
                $g_CancelRequested = True
                GUICtrlSetData($idLblGlobalStatus, "Annulation demandee...")
                _Log("Annulation demandee par l'utilisateur.")
            EndIf
    EndSwitch
WEnd

; ============================================================================
; CREATION GUI
; ============================================================================

Func _CreateGUI()
    $hGUI = GUICreate( _
        "Deploiement postes - WAPT / PsExec / WOL", _
        1220, 870, _
        -1, -1, _
        BitOR($GUI_SS_DEFAULT_GUI, $WS_SIZEBOX, $WS_MAXIMIZEBOX, $WS_MINIMIZEBOX) _
    )

    GUICtrlCreateLabel("IP broadcast :", 20, 20, 100, 20)
    $idInputIP = GUICtrlCreateInput($IPAddress, 120, 16, 180, 24)

    GUICtrlCreateLabel("CSV salle :", 20, 55, 100, 20)
    $idInputCSV = GUICtrlCreateInput($Salle, 120, 51, 760, 24)
    $idBtnBrowseCSV = GUICtrlCreateButton("Parcourir...", 890, 50, 100, 26)
    $idBtnLoadCSV = GUICtrlCreateButton("Charger CSV", 1000, 50, 120, 26)

    GUICtrlCreateLabel("Utilisateur :", 20, 90, 100, 20)
    $idInputUser = GUICtrlCreateInput($UserName, 120, 86, 260, 24)

    GUICtrlCreateLabel("Mot de passe :", 400, 90, 100, 20)
    $idInputPass = GUICtrlCreateInput($PasswordName, 510, 86, 240, 24, $ES_PASSWORD)

    GUICtrlCreateLabel("Commande a deployer :", 20, 125, 140, 20)
    $idInputApp = GUICtrlCreateInput($Chem_app_a_deployer, 160, 121, 960, 24)

    GUICtrlCreateLabel("URL config WAPT :", 20, 160, 140, 20)
    $idInputConfigURL = GUICtrlCreateInput($WaptConfigUrl, 160, 156, 960, 24)

    $idBtnWake = GUICtrlCreateButton("Demarrer les PC", 20, 200, 150, 35)
    $idBtnUninstall = GUICtrlCreateButton("Desinstaller WAPT", 190, 200, 150, 35)
    $idBtnDeploy = GUICtrlCreateButton("Deployer WAPT", 360, 200, 150, 35)
    $idBtnConfig = GUICtrlCreateButton("Configurer WAPT", 530, 200, 150, 35)
    $idBtnShutdown = GUICtrlCreateButton("Eteindre les PC", 700, 200, 150, 35)
    $idBtnCancel = GUICtrlCreateButton("Annuler", 870, 200, 100, 35)
    $idBtnSaveLog = GUICtrlCreateButton("Exporter journal", 980, 200, 140, 35)
    $idBtnClearLog = GUICtrlCreateButton("Vider journal", 1130, 200, 70, 35)
    GUICtrlSetState($idBtnCancel, $GUI_DISABLE)

    GUICtrlCreateGroup("Suivi de tache", 20, 250, 1180, 100)
    GUICtrlCreateLabel("Tache :", 35, 275, 50, 20)
    $idLblTask = GUICtrlCreateLabel("Aucune", 90, 275, 480, 20)

    GUICtrlCreateLabel("Poste :", 35, 300, 50, 20)
    $idLblCurrentPC = GUICtrlCreateLabel("-", 90, 300, 480, 20)

    GUICtrlCreateLabel("Etat :", 630, 275, 40, 20)
    $idLblGlobalStatus = GUICtrlCreateLabel("En attente", 675, 275, 420, 20)

    $idProgressBar = GUICtrlCreateProgress(35, 318, 1040, 20)
    $idLblProgressPct = GUICtrlCreateLabel("0 %", 1085, 315, 70, 20, $SS_RIGHT)
    GUICtrlCreateGroup("", -99, -99, 1, 1)

    GUICtrlCreateLabel("Machines :", 20, 365, 100, 20)
    $idListView = GUICtrlCreateListView("Nom du PC|Adresse MAC|Etat|Detail", 20, 390, 610, 450)
    $hListView = GUICtrlGetHandle($idListView)
    _GUICtrlListView_SetColumnWidth($hListView, 0, 180)
    _GUICtrlListView_SetColumnWidth($hListView, 1, 170)
    _GUICtrlListView_SetColumnWidth($hListView, 2, 110)
    _GUICtrlListView_SetColumnWidth($hListView, 3, 130)

    GUICtrlCreateLabel("Journal detaille :", 650, 365, 150, 20)
    $idEditLog = GUICtrlCreateEdit("", 650, 390, 550, 450, BitOR($ES_MULTILINE, $ES_AUTOVSCROLL, $ES_READONLY, $WS_VSCROLL))
EndFunc

; ============================================================================
; OUTILS GENERAUX
; ============================================================================

Func _ReadGUISettings()
    $IPAddress = GUICtrlRead($idInputIP)
    $Salle = GUICtrlRead($idInputCSV)
    $UserName = GUICtrlRead($idInputUser)
    $PasswordName = GUICtrlRead($idInputPass)
    $Chem_app_a_deployer = GUICtrlRead($idInputApp)
    $WaptConfigUrl = GUICtrlRead($idInputConfigURL)
EndFunc

Func _CheckCSVLoaded()
    If Not IsArray($rArrayCSV_MAC) Then
        MsgBox($MB_ICONWARNING, "CSV non charge", "Charge d'abord un fichier CSV.")
        Return False
    EndIf

    If $rArrayCSV_MAC[0][0] < 1 Then
        MsgBox($MB_ICONWARNING, "CSV vide", "Le fichier CSV ne contient aucune machine.")
        Return False
    EndIf

    Return True
EndFunc

Func _Log($sText)
    Local $sTime = "[" & @HOUR & ":" & @MIN & ":" & @SEC & "] "
    Local $sCurrent = GUICtrlRead($idEditLog)
    GUICtrlSetData($idEditLog, $sCurrent & $sTime & $sText & @CRLF)

    Local $hEdit = GUICtrlGetHandle($idEditLog)
    _GUICtrlEdit_LineScroll($hEdit, 0, _GUICtrlEdit_GetLineCount($hEdit))

    ConsoleWrite($sTime & $sText & @CRLF)
EndFunc

Func _ExportLog()
    Local $sFile = FileSaveDialog("Exporter le journal", @ScriptDir, "Fichier texte (*.txt)", 16, "journal_deploiement.txt")
    If @error Then Return

    Local $hFile = FileOpen($sFile, 2 + 8)
    If $hFile = -1 Then
        MsgBox($MB_ICONERROR, "Erreur", "Impossible d'ecrire le fichier.")
        Return
    EndIf

    FileWrite($hFile, GUICtrlRead($idEditLog))
    FileClose($hFile)
    _Log("Journal exporte vers : " & $sFile)
EndFunc

Func _SetButtonsBusy($bBusy)
    Local $iStateMain = $GUI_ENABLE
    Local $iStateCancel = $GUI_DISABLE

    If $bBusy Then
        $iStateMain = $GUI_DISABLE
        $iStateCancel = $GUI_ENABLE
    EndIf

    GUICtrlSetState($idBtnBrowseCSV, $iStateMain)
    GUICtrlSetState($idBtnLoadCSV, $iStateMain)
    GUICtrlSetState($idBtnWake, $iStateMain)
    GUICtrlSetState($idBtnUninstall, $iStateMain)
    GUICtrlSetState($idBtnDeploy, $iStateMain)
    GUICtrlSetState($idBtnConfig, $iStateMain)
    GUICtrlSetState($idBtnShutdown, $iStateMain)
    GUICtrlSetState($idBtnClearLog, $iStateMain)
    GUICtrlSetState($idBtnCancel, $iStateCancel)

    GUICtrlSetState($idBtnSaveLog, $GUI_ENABLE)
EndFunc

Func _TaskStart($sTaskName, $iTotal)
    $g_TaskRunning = True
    $g_CancelRequested = False
    $g_TaskName = $sTaskName
    $g_TaskStartTimer = TimerInit()

    _SetButtonsBusy(True)
    GUICtrlSetData($idLblTask, $sTaskName)
    GUICtrlSetData($idLblCurrentPC, "-")
    GUICtrlSetData($idLblGlobalStatus, "Initialisation...")
    GUICtrlSetData($idProgressBar, 0)
    GUICtrlSetData($idLblProgressPct, "0 %")

    _Log("============================================================")
    _Log("Debut de la tache : " & $sTaskName)
    _Log("Nombre de postes cibles : " & $iTotal)
    _Log("Mode debug : ShowConsole=" & $g_ShowConsole & " | KeepConsoleOpen=" & $g_KeepConsoleOpen & " | UseDetachForPsExec=" & $g_UseDetachForPsExec & " | DebugMaxHosts=" & $g_DebugMaxHosts)
EndFunc

Func _TaskFinish($sFinalStatus)
    If Not $g_CancelRequested Then
        GUICtrlSetData($idProgressBar, 100)
        GUICtrlSetData($idLblProgressPct, "100 %")
    EndIf

    GUICtrlSetData($idLblCurrentPC, "-")
    GUICtrlSetData($idLblGlobalStatus, $sFinalStatus)

    If $g_CancelRequested Then
        GUICtrlSetData($idLblGlobalStatus, "Annule")
    EndIf

    _Log("Fin de la tache : " & $g_TaskName)
    _Log("Duree totale : " & _FormatDuration(TimerDiff($g_TaskStartTimer)))
    _Log("Statut final : " & GUICtrlRead($idLblGlobalStatus))
    _Log("============================================================")

    $g_TaskRunning = False
    _SetButtonsBusy(False)
EndFunc

Func _UpdateProgress($iDone, $iTotal, $sStatus = "")
    Local $iPct = 0
    If $iTotal > 0 Then
        $iPct = Int(($iDone / $iTotal) * 100)
        If $iPct > 100 Then $iPct = 100
        If $iPct < 0 Then $iPct = 0
    EndIf

    GUICtrlSetData($idProgressBar, $iPct)
    GUICtrlSetData($idLblProgressPct, $iPct & " %")
    If $sStatus <> "" Then GUICtrlSetData($idLblGlobalStatus, $sStatus)
EndFunc

Func _FormatDuration($iMs)
    Local $iSec = Int($iMs / 1000)
    Local $iMin = Int($iSec / 60)
    $iSec = Mod($iSec, 60)
    Return $iMin & " min " & $iSec & " s"
EndFunc

Func _MaskPasswordInCommand($sCommand)
    Local $sMasked = StringRegExpReplace($sCommand, '(-p\s+")([^"]*)(")', '\1********\3')
    $sMasked = StringRegExpReplace($sMasked, '(-p\s+)(\S+)', '\1********')
    Return $sMasked
EndFunc

Func _GetRunWindowMode()
    If $g_ShowConsole Then
        Return @SW_SHOW
    Else
        Return @SW_HIDE
    EndIf
EndFunc

Func _WrapCommand($sCommand)
    Local $sCmdSwitch = "/d /c"
    If $g_KeepConsoleOpen Then $sCmdSwitch = "/d /k"
    Return @ComSpec & ' ' & $sCmdSwitch & ' ' & $sCommand & ' & echo __EXITCODE__:%errorlevel%'
EndFunc

Func _ExtractExitCode(ByRef $sOut)
    Local $iExit = -99999
    Local $aMatch = StringRegExp($sOut, "__EXITCODE__:(-?\d+)", 1)

    If Not @error Then
        $iExit = Number($aMatch[0])
        $sOut = StringRegExpReplace($sOut, "(?is)\r?\n?__EXITCODE__:-?\d+\r?\n?", @CRLF)
    EndIf

    Return $iExit
EndFunc

Func _LooksLikeError($sText)
    Local $s = StringLower($sText)
    If StringInStr($s, "error") Then Return True
    If StringInStr($s, "failed") Then Return True
    If StringInStr($s, "access is denied") Then Return True
    If StringInStr($s, "network path was not found") Then Return True
    If StringInStr($s, "could not") Then Return True
    If StringInStr($s, "impossible") Then Return True
    If StringInStr($s, "not found") Then Return True
    Return False
EndFunc

Func _IsSuccess($iExitCode, $sOut, $sErr)
    If $iExitCode <> 0 Then Return False
    If StringStripWS($sErr, 8) <> "" Then Return False
    If _LooksLikeError($sOut) Then Return False
    Return True
EndFunc

Func _PumpUI()
    While 1
        Local $msg = GUIGetMsg()
        If $msg = 0 Then ExitLoop

        Switch $msg
            Case $GUI_EVENT_CLOSE
                If $g_TaskRunning Then
                    If Not $g_CancelRequested Then
                        $g_CancelRequested = True
                        GUICtrlSetData($idLblGlobalStatus, "Annulation demandee...")
                        _Log("Fermeture demandee : annulation de la tache en cours.")
                    EndIf
                Else
                    Exit
                EndIf

            Case $idBtnCancel
                If $g_TaskRunning And Not $g_CancelRequested Then
                    $g_CancelRequested = True
                    GUICtrlSetData($idLblGlobalStatus, "Annulation demandee...")
                    _Log("Annulation demandee par l'utilisateur.")
                EndIf

            Case $idBtnSaveLog
                _ExportLog()
        EndSwitch
    WEnd
EndFunc

Func _KillProcessTree($iPID)
    If $iPID <= 0 Then Return
    RunWait(@ComSpec & ' /c taskkill /PID ' & $iPID & ' /T /F >nul 2>&1', "", @SW_HIDE)
EndFunc

Func _CleanupJobs(ByRef $aJobs)
    Local $iTotal = UBound($aJobs) - 1

    For $j = 1 To $iTotal
        If $aJobs[$j][1] > 0 Then
            If ProcessExists($aJobs[$j][1]) Then
                _KillProcessTree($aJobs[$j][1])
            EndIf
        EndIf
    Next
EndFunc

Func _GetTargetCount()
    If Not IsArray($rArrayCSV_MAC) Then Return 0

    Local $iTotal = $rArrayCSV_MAC[0][0]

    If $g_DebugMaxHosts > 0 Then
        If $g_DebugMaxHosts < $iTotal Then
            Return $g_DebugMaxHosts
        EndIf
    EndIf

    Return $iTotal
EndFunc

Func _GetPsExecDetachFlag()
    If $g_UseDetachForPsExec Then
        Return "-d "
    EndIf
    Return ""
EndFunc

; ============================================================================
; LISTVIEW / ETATS
; ============================================================================

Func _RefreshListView()
    Local $iOldUBound = UBound($g_aRowCtrlIds)
    If $iOldUBound > 1 Then
        For $i = 1 To $iOldUBound - 1
            If $g_aRowCtrlIds[$i] <> 0 Then GUICtrlDelete($g_aRowCtrlIds[$i])
        Next
    EndIf

    If Not IsArray($rArrayCSV_MAC) Then
        ReDim $g_aRowCtrlIds[1]
        Return
    EndIf

    ReDim $g_aRowCtrlIds[$rArrayCSV_MAC[0][0] + 1]

    For $i = 1 To $rArrayCSV_MAC[0][0]
        $g_aRowCtrlIds[$i] = GUICtrlCreateListViewItem($rArrayCSV_MAC[$i][0] & "|" & $rArrayCSV_MAC[$i][1] & "|PRET|-", $idListView)
        GUICtrlSetColor($g_aRowCtrlIds[$i], 0x000000)
    Next
EndFunc

Func _SetRowState($iRow, $sState, $sDetail = "")
    If Not IsArray($rArrayCSV_MAC) Then Return
    If $iRow < 1 Or $iRow > $rArrayCSV_MAC[0][0] Then Return

    Local $sPC = $rArrayCSV_MAC[$iRow][0]
    Local $sMAC = $rArrayCSV_MAC[$iRow][1]

    GUICtrlSetData($g_aRowCtrlIds[$iRow], $sPC & "|" & $sMAC & "|" & $sState & "|" & $sDetail)

    Switch $sState
        Case "OK", "Réussi"
            GUICtrlSetColor($g_aRowCtrlIds[$iRow], 0x008000)
        Case "ERREUR"
            GUICtrlSetColor($g_aRowCtrlIds[$iRow], 0xC00000)
        Case "EN COURS", "LANCEMENT", "PING", "VERIF", "ARRET"
            GUICtrlSetColor($g_aRowCtrlIds[$iRow], 0xCC6600)
        Case "ANNULE"
            GUICtrlSetColor($g_aRowCtrlIds[$iRow], 0x808080)
        Case "SESSION ACTIVE"
            GUICtrlSetColor($g_aRowCtrlIds[$iRow], 0x800080)
        Case Else
            GUICtrlSetColor($g_aRowCtrlIds[$iRow], 0x000000)
    EndSwitch
EndFunc

; ============================================================================
; CSV
; ============================================================================

Func Lecture_CSV_MAC($fichier_MAC)
    _TaskStart("Chargement du fichier CSV", 1)
    GUICtrlSetData($idLblCurrentPC, $fichier_MAC)

    If Not FileExists($fichier_MAC) Then
        _Log("ERREUR : fichier introuvable : " & $fichier_MAC)
        _TaskFinish("Erreur")
        MsgBox($MB_ICONERROR, "Erreur", "Fichier introuvable : " & $fichier_MAC)
        Return False
    EndIf

    Local $ret = _FileReadToArray($fichier_MAC, $rArrayCSV_MAC, Default, ',')
    If @error Then
        _Log("ERREUR : lecture du CSV impossible. Code = " & @error)
        _TaskFinish("Erreur")
        MsgBox($MB_ICONERROR, "Erreur CSV", "Impossible de lire le fichier CSV.")
        Return False
    EndIf

    For $i = 1 To $rArrayCSV_MAC[0][0]
        $rArrayCSV_MAC[$i][1] = StringReplace($rArrayCSV_MAC[$i][1], ":", "")
    Next

    _RefreshListView()
    _Log("CSV charge.")
    _Log("Nombre de postes trouves : " & $rArrayCSV_MAC[0][0])
    _TaskFinish("CSV charge")
    Return True
EndFunc

; ============================================================================
; WOL
; ============================================================================

Func DemarragePC()
    Local $iCount = _GetTargetCount()
    Local $iDone = 0

    _TaskStart("Demarrage des postes (Wake-on-LAN)", $iCount)

    For $i = 1 To $iCount
        If $g_CancelRequested Then ExitLoop

        Local $Nom_PC = $rArrayCSV_MAC[$i][0]
        Local $MACAddress = $rArrayCSV_MAC[$i][1]

        GUICtrlSetData($idLblCurrentPC, $Nom_PC)
        _SetRowState($i, "EN COURS", "Envoi WOL")
        _Log("[" & $Nom_PC & "] Envoi du magic packet sur " & $IPAddress & " / MAC=" & $MACAddress)

        UDPStartUp()
        Local $connexion = UDPOpen($IPAddress, 7)
        Local $res = UDPSend($connexion, GenerateMagicPacket($MACAddress))
        UDPCloseSocket($connexion)
        UDPShutdown()

        _Log("[" & $Nom_PC & "] Retour UDPSend = " & $res)
    Next

    Local $aPending[$iCount + 1]
    Local $aStartTime[$iCount + 1]

    For $i = 1 To $iCount
        $aPending[$i] = True
        $aStartTime[$i] = TimerInit()
        _SetRowState($i, "PING", "Attente reponse")
    Next

    While $iDone < $iCount
        _PumpUI()

        If $g_CancelRequested Then
            For $i = 1 To $iCount
                If $aPending[$i] Then
                    _SetRowState($i, "ANNULE", "Annulation utilisateur")
                    $aPending[$i] = False
                    $iDone += 1
                EndIf
            Next
            ExitLoop
        EndIf

        For $i = 1 To $iCount
            If Not $aPending[$i] Then ContinueLoop

            Local $Nom_PC = $rArrayCSV_MAC[$i][0]
            GUICtrlSetData($idLblCurrentPC, $Nom_PC)

            If Ping($Nom_PC, 250) > 0 Then
                _SetRowState($i, "OK", "Repond au ping")
                _Log("[" & $Nom_PC & "] OK : le poste repond au ping.")
                $aPending[$i] = False
                $iDone += 1
            ElseIf TimerDiff($aStartTime[$i]) > 120000 Then
                _SetRowState($i, "ERREUR", "Pas de reponse ping")
                _Log("[" & $Nom_PC & "] ERREUR : aucune reponse apres reveil.")
                $aPending[$i] = False
                $iDone += 1
            EndIf
        Next

        _UpdateProgress($iDone, $iCount, "Verification des reponses ping...")
        Sleep(400)
    WEnd

    _TaskFinish("Demarrage termine")
EndFunc

Func HexToChar($strHex)
    Return Chr(Dec($strHex))
EndFunc

Func GenerateMagicPacket($strMACAddress)
    Local $MagicPacket = ""
    Local $MACData = ""

    For $p = 1 To 11 Step 2
        $MACData &= HexToChar(StringMid($strMACAddress, $p, 2))
    Next

    For $p = 1 To 6
        $MagicPacket = HexToChar("ff") & $MagicPacket
    Next

    For $p = 1 To 16
        $MagicPacket &= $MACData
    Next

    Return $MagicPacket
EndFunc

; ============================================================================
; EXECUTION PARALLELE GENERIQUE
; Colonnes de job :
; [0] row index
; [1] pid
; [2] stdout
; [3] stderr
; [4] timer start
; [5] exit code
; [6] done (0/1)
; ============================================================================

Func _RunParallelCommandSet(ByRef $aJobs, $sTaskLabel)
    Local $iTotal = UBound($aJobs) - 1
    Local $iDone = 0
    Local $iOk = 0
    Local $iErr = 0
    Local $iCancel = 0

    While $iDone < $iTotal
        _PumpUI()

        If $g_CancelRequested Then
            For $j = 1 To $iTotal
                If $aJobs[$j][6] = 1 Then ContinueLoop

                Local $iRow = $aJobs[$j][0]
                Local $iPID = $aJobs[$j][1]

                If $iPID > 0 And ProcessExists($iPID) Then
                    _KillProcessTree($iPID)
                EndIf

                $aJobs[$j][6] = 1
                _SetRowState($iRow, "ANNULE", "Tache interrompue")
                _Log("[" & $rArrayCSV_MAC[$iRow][0] & "] ANNULE")
                $iDone += 1
                $iCancel += 1
                _UpdateProgress($iDone, $iTotal, "Annulation en cours...")
            Next
            ExitLoop
        EndIf

        For $j = 1 To $iTotal
            If $aJobs[$j][6] = 1 Then ContinueLoop

            Local $iRow = $aJobs[$j][0]
            Local $iPID = $aJobs[$j][1]

            If $iPID <= 0 Then
                $aJobs[$j][6] = 1
                _SetRowState($iRow, "ERREUR", "Lancement impossible")
                _Log("[" & $rArrayCSV_MAC[$iRow][0] & "] ERREUR : PID invalide.")
                $iDone += 1
                $iErr += 1
                _UpdateProgress($iDone, $iTotal, "Execution en parallele...")
                ContinueLoop
            EndIf

            GUICtrlSetData($idLblCurrentPC, $rArrayCSV_MAC[$iRow][0])

            $aJobs[$j][2] &= StdoutRead($iPID)
            $aJobs[$j][3] &= StderrRead($iPID)

            If Not ProcessExists($iPID) Then
                $aJobs[$j][2] &= StdoutRead($iPID)
                $aJobs[$j][3] &= StderrRead($iPID)

                Local $sOut = $aJobs[$j][2]
                Local $sErr = $aJobs[$j][3]
                Local $iExit = _ExtractExitCode($sOut)
                Local $sPC = $rArrayCSV_MAC[$iRow][0]
                Local $sDuration = _FormatDuration(TimerDiff($aJobs[$j][4]))

                $aJobs[$j][5] = $iExit
                $aJobs[$j][2] = $sOut
                $aJobs[$j][3] = $sErr
                $aJobs[$j][6] = 1

                _Log("[" & $sPC & "] Fin de commande. ExitCode=" & $iExit & " | Duree=" & $sDuration)

                If StringStripWS($sOut, 8) <> "" Then
                    _Log("[" & $sPC & "] STDOUT : " & StringStripCR($sOut))
                Else
                    _Log("[" & $sPC & "] STDOUT : <vide>")
                EndIf

                If StringStripWS($sErr, 8) <> "" Then
                    _Log("[" & $sPC & "] STDERR : " & StringStripCR($sErr))
                Else
                    _Log("[" & $sPC & "] STDERR : <vide>")
                EndIf

                If $iExit = 0 Then
                    _SetRowState($iRow, "Réussi", "ExitCode " & $iExit)
                    $iOk += 1
                Else
                    _SetRowState($iRow, "ERREUR", "ExitCode " & $iExit)
                    $iErr += 1
                EndIf

                $iDone += 1
                _UpdateProgress($iDone, $iTotal, "Execution en parallele...")
            EndIf
        Next

        Sleep(400)
    WEnd

    _CleanupJobs($aJobs)
    _Log("Resume " & $sTaskLabel & " : OK=" & $iOk & " | ERREURS=" & $iErr & " | ANNULES=" & $iCancel)
EndFunc

; ============================================================================
; DESINSTALL / DEPLOY / CONFIG
; ============================================================================

Func Desinstall()
    Local $iCount = _GetTargetCount()
    Local $aJobs[$iCount + 1][7]
    Local $sDetach = _GetPsExecDetachFlag()

    _TaskStart("Desinstallation de WAPT", $iCount)

    For $i = 1 To $iCount
        If $g_CancelRequested Then ExitLoop

        Local $Nom_PC = $rArrayCSV_MAC[$i][0]
        Local $sCmd = 'PsExec64.exe /accepteula ' & $sDetach & '-h -n 20000 -realtime \\' & $Nom_PC & _
                ' -u "' & $UserName & '" -p "' & $PasswordName & '"' & _
                ' C:\progra~2\wapt\unins000.exe /VERYSILENT /purge_wapt_dir=1'

        GUICtrlSetData($idLblCurrentPC, $Nom_PC)
        _SetRowState($i, "LANCEMENT", "Desinstallation")
        _Log("[" & $Nom_PC & "] Lancement de la desinstallation.")
        _Log("[" & $Nom_PC & "] Commande : " & _MaskPasswordInCommand($sCmd))

        Local $iPID = Run(_WrapCommand($sCmd), "", _GetRunWindowMode(), BitOR($STDOUT_CHILD, $STDERR_CHILD))
        _Log("[" & $Nom_PC & "] PID local = " & $iPID)

        $aJobs[$i][0] = $i
        $aJobs[$i][1] = $iPID
        $aJobs[$i][2] = ""
        $aJobs[$i][3] = ""
        $aJobs[$i][4] = TimerInit()
        $aJobs[$i][5] = 0
        $aJobs[$i][6] = 0

        If $iPID > 0 Then _SetRowState($i, "EN COURS", "Commande envoyee")
    Next

    _RunParallelCommandSet($aJobs, "Desinstallation WAPT")
    _TaskFinish("Desinstallation terminee")
EndFunc

Func Deploy()
    Local $iCount = _GetTargetCount()
    Local $aJobs[$iCount + 1][7]
    Local $sDetach = _GetPsExecDetachFlag()

    _TaskStart("Deploiement de WAPT", $iCount)

    For $i = 1 To $iCount
        If $g_CancelRequested Then ExitLoop

        Local $Nom_PC = $rArrayCSV_MAC[$i][0]
        Local $sCmd = 'PsExec64.exe /accepteula ' & $sDetach & '-i -c -f -h -n 20000 -realtime \\' & $Nom_PC & _
                ' -u "' & $UserName & '" -p "' & $PasswordName & '" ' & _
                $Chem_app_a_deployer

        GUICtrlSetData($idLblCurrentPC, $Nom_PC)
        _SetRowState($i, "LANCEMENT", "Deploiement")
        _Log("[" & $Nom_PC & "] Lancement du deploiement.")
        _Log("[" & $Nom_PC & "] Commande : " & _MaskPasswordInCommand($sCmd))

        Local $iPID = Run(_WrapCommand($sCmd), "", _GetRunWindowMode(), BitOR($STDOUT_CHILD, $STDERR_CHILD))
        _Log("[" & $Nom_PC & "] PID local = " & $iPID)

        $aJobs[$i][0] = $i
        $aJobs[$i][1] = $iPID
        $aJobs[$i][2] = ""
        $aJobs[$i][3] = ""
        $aJobs[$i][4] = TimerInit()
        $aJobs[$i][5] = 0
        $aJobs[$i][6] = 0

        If $iPID > 0 Then _SetRowState($i, "EN COURS", "Commande envoyee")
    Next

    _RunParallelCommandSet($aJobs, "Deploiement WAPT")
    _TaskFinish("Deploiement termine")
EndFunc

Func Config()
    Local $iCount = _GetTargetCount()
    Local $aJobs[$iCount + 1][7]
    Local $sDetach = _GetPsExecDetachFlag()

    _TaskStart("Configuration de WAPT", $iCount)

    For $i = 1 To $iCount
        If $g_CancelRequested Then ExitLoop

        Local $Nom_PC = $rArrayCSV_MAC[$i][0]
        Local $sCmd = 'PsExec64.exe /accepteula ' & $sDetach & '-i -h -n 20000 -realtime \\' & $Nom_PC & _
                ' -u "' & $UserName & '" -p "' & $PasswordName & '"' & _
                ' C:\progra~2\wapt\wapt-get.exe reset-config-from-url "' & $WaptConfigUrl & '"'

        GUICtrlSetData($idLblCurrentPC, $Nom_PC)
        _SetRowState($i, "LANCEMENT", "Configuration")
        _Log("[" & $Nom_PC & "] Lancement de la configuration.")
        _Log("[" & $Nom_PC & "] URL : " & $WaptConfigUrl)
        _Log("[" & $Nom_PC & "] Commande : " & _MaskPasswordInCommand($sCmd))

        Local $iPID = Run(_WrapCommand($sCmd), "", _GetRunWindowMode(), BitOR($STDOUT_CHILD, $STDERR_CHILD))
        _Log("[" & $Nom_PC & "] PID local = " & $iPID)

        $aJobs[$i][0] = $i
        $aJobs[$i][1] = $iPID
        $aJobs[$i][2] = ""
        $aJobs[$i][3] = ""
        $aJobs[$i][4] = TimerInit()
        $aJobs[$i][5] = 0
        $aJobs[$i][6] = 0

        If $iPID > 0 Then _SetRowState($i, "EN COURS", "Commande envoyee")
    Next

    _RunParallelCommandSet($aJobs, "Configuration WAPT")
    _TaskFinish("Configuration terminee")
EndFunc

; ============================================================================
; EXTINCTION
; ============================================================================

Func Extinction_poste()
    Local $iCount = _GetTargetCount()
    Local $aCheckJobs[$iCount + 1][7]
    Local $aShutdownRows[1]
    Local $iShutdownCount = 0

    _TaskStart("Extinction des postes", $iCount)

    _Log("Phase 1 : verification des sessions avec psloggedon.exe")

    For $i = 1 To $iCount
        If $g_CancelRequested Then ExitLoop

        Local $Nom_PC = $rArrayCSV_MAC[$i][0]
        Local $sCmd = 'psloggedon.exe \\' & $Nom_PC & ' -accepteula'

        GUICtrlSetData($idLblCurrentPC, $Nom_PC)
        _SetRowState($i, "VERIF", "Controle session")
        _Log("[" & $Nom_PC & "] Verification session.")
        _Log("[" & $Nom_PC & "] Commande : " & $sCmd)

        Local $iPID = Run(_WrapCommand($sCmd), "", _GetRunWindowMode(), BitOR($STDOUT_CHILD, $STDERR_CHILD))
        _Log("[" & $Nom_PC & "] PID local = " & $iPID)

        $aCheckJobs[$i][0] = $i
        $aCheckJobs[$i][1] = $iPID
        $aCheckJobs[$i][2] = ""
        $aCheckJobs[$i][3] = ""
        $aCheckJobs[$i][4] = TimerInit()
        $aCheckJobs[$i][5] = 0
        $aCheckJobs[$i][6] = 0
    Next

    _RunParallelCommandSet($aCheckJobs, "Verification sessions")

    If $g_CancelRequested Then
        _TaskFinish("Extinction annulee")
        Return
    EndIf

    _Log("Phase 2 : analyse des sessions detectees")

    For $i = 1 To $iCount
        Local $sOut = $aCheckJobs[$i][2]
        Local $sErr = $aCheckJobs[$i][3]
        Local $iExit = $aCheckJobs[$i][5]
        Local $Nom_PC = $rArrayCSV_MAC[$i][0]

        If Not _IsSuccess($iExit, $sOut, $sErr) Then
            _SetRowState($i, "ERREUR", "Controle session KO")
            _Log("[" & $Nom_PC & "] ERREUR : verification de session non exploitable, extinction ignoree.")
            ContinueLoop
        EndIf

        Local $sUser = _GetLoggedOnUser($sOut & @CRLF & $sErr)

        If $sUser <> "" Then
            _SetRowState($i, "SESSION ACTIVE", $sUser)
            _Log("[" & $Nom_PC & "] Session active detectee : " & $sUser)
        Else
            $iShutdownCount += 1
            ReDim $aShutdownRows[$iShutdownCount + 1]
            $aShutdownRows[$iShutdownCount] = $i
            _SetRowState($i, "ARRET", "Pret a eteindre")
            _Log("[" & $Nom_PC & "] Aucun utilisateur detecte, extinction autorisee.")
        EndIf
    Next

    If $iShutdownCount = 0 Then
        _Log("Aucun poste eligible a l'extinction.")
        _TaskFinish("Aucun poste a eteindre")
        Return
    EndIf

    _Log("Phase 3 : lancement des extinctions en parallele")

    Local $aStopJobs[$iShutdownCount + 1][7]

    For $j = 1 To $iShutdownCount
        If $g_CancelRequested Then ExitLoop

        Local $iRow = $aShutdownRows[$j]
        Local $Nom_PC = $rArrayCSV_MAC[$iRow][0]
        Local $sCmd = 'psshutdown.exe \\' & $Nom_PC & _
                ' -u "' & $UserName & '" -p "' & $PasswordName & '"' & _
                ' -f -s -accepteula'

        GUICtrlSetData($idLblCurrentPC, $Nom_PC)
        _SetRowState($iRow, "ARRET", "Commande envoyee")
        _Log("[" & $Nom_PC & "] Envoi commande d'extinction.")
        _Log("[" & $Nom_PC & "] Commande : " & _MaskPasswordInCommand($sCmd))

        Local $iPID = Run(_WrapCommand($sCmd), "", _GetRunWindowMode(), BitOR($STDOUT_CHILD, $STDERR_CHILD))
        _Log("[" & $Nom_PC & "] PID local = " & $iPID)

        $aStopJobs[$j][0] = $iRow
        $aStopJobs[$j][1] = $iPID
        $aStopJobs[$j][2] = ""
        $aStopJobs[$j][3] = ""
        $aStopJobs[$j][4] = TimerInit()
        $aStopJobs[$j][5] = 0
        $aStopJobs[$j][6] = 0
    Next

    _RunParallelCommandSet($aStopJobs, "Commande extinction")

    If $g_CancelRequested Then
        _TaskFinish("Extinction annulee")
        Return
    EndIf

    _Log("Phase 4 : verification de l'arret des postes")

    Local $iDone = 0
    Local $aPending[$iShutdownCount + 1]
    Local $aStartTime[$iShutdownCount + 1]

    For $j = 1 To $iShutdownCount
        $aPending[$j] = True
        $aStartTime[$j] = TimerInit()
        _SetRowState($aShutdownRows[$j], "PING", "Attente extinction")
    Next

    While $iDone < $iShutdownCount
        _PumpUI()

        If $g_CancelRequested Then
            For $j = 1 To $iShutdownCount
                If $aPending[$j] Then
                    _SetRowState($aShutdownRows[$j], "ANNULE", "Annulation utilisateur")
                    $aPending[$j] = False
                    $iDone += 1
                EndIf
            Next
            ExitLoop
        EndIf

        For $j = 1 To $iShutdownCount
            If Not $aPending[$j] Then ContinueLoop

            Local $iRow = $aShutdownRows[$j]
            Local $Nom_PC = $rArrayCSV_MAC[$iRow][0]
            GUICtrlSetData($idLblCurrentPC, $Nom_PC)

            If Ping($Nom_PC, 250) = 0 Then
                _SetRowState($iRow, "OK", "Poste eteint")
                _Log("[" & $Nom_PC & "] OK : le poste ne repond plus au ping.")
                $aPending[$j] = False
                $iDone += 1
            ElseIf TimerDiff($aStartTime[$j]) > 120000 Then
                _SetRowState($iRow, "ERREUR", "Toujours joignable")
                _Log("[" & $Nom_PC & "] ERREUR : le poste est toujours joignable.")
                $aPending[$j] = False
                $iDone += 1
            EndIf
        Next

        _UpdateProgress($iDone, $iShutdownCount, "Verification des extinctions...")
        Sleep(400)
    WEnd

    _TaskFinish("Extinction terminee")
EndFunc

Func _GetLoggedOnUser($sText)
    Local $s = StringLower($sText)

    If StringInStr($s, "no one is logged on") Then Return ""
    If StringInStr($s, "no users are logged on") Then Return ""
    If StringInStr($s, "nobody is logged on") Then Return ""

    Local $aUser = StringRegExp($sText, '([A-Za-z0-9._-]+\\[A-Za-z0-9._$-]+)', 1)
    If Not @error Then Return $aUser[0]

    Return ""
EndFunc