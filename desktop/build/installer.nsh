; 出现在谱文件的“打开方式”里，但不改现在的默认程序：装了 Guitar Pro 的人双击 .gp 还是它
!macro eachScore ACTION
  !insertmacro ${ACTION} ".gp"
  !insertmacro ${ACTION} ".gp3"
  !insertmacro ${ACTION} ".gp4"
  !insertmacro ${ACTION} ".gp5"
  !insertmacro ${ACTION} ".gpx"
  !insertmacro ${ACTION} ".alphatex"
  !insertmacro ${ACTION} ".atex"
!macroend

!macro offerOpen EXT
  WriteRegStr SHELL_CONTEXT "Software\Classes\${EXT}\OpenWithProgids" "Bapu.Score" ""
!macroend

!macro withdrawOpen EXT
  DeleteRegValue SHELL_CONTEXT "Software\Classes\${EXT}\OpenWithProgids" "Bapu.Score"
!macroend

!macro refreshIcons
  System::Call "shell32::SHChangeNotify(i 0x08000000, i 0, p 0, p 0)"
!macroend

!macro customInstall
  WriteRegStr SHELL_CONTEXT "Software\Classes\Bapu.Score" "" "乐谱"
  WriteRegStr SHELL_CONTEXT "Software\Classes\Bapu.Score\DefaultIcon" "" "$INSTDIR\resources\score.ico"
  WriteRegStr SHELL_CONTEXT "Software\Classes\Bapu.Score\shell\open\command" "" '"$INSTDIR\${APP_EXECUTABLE_FILENAME}" "%1"'
  !insertmacro eachScore offerOpen
  !insertmacro refreshIcons
!macroend

!macro customUnInstall
  DeleteRegKey SHELL_CONTEXT "Software\Classes\Bapu.Score"
  !insertmacro eachScore withdrawOpen
  !insertmacro refreshIcons
!macroend
