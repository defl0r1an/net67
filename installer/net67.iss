; Установщик net67 (Inno Setup 6).
;
; Собирается из папки artifact\, которую делает scripts\build_local.ps1.
; Готовый .exe кладётся в installer\output\.
;
; Установщик НЕ подписан: внутри корпоративной сети менеджеры ставят его
; сами, и SmartScreen покажет предупреждение «Windows защитила ваш
; компьютер» -> «Подробнее» -> «Выполнить в любом случае». Антивирус может
; забрать в карантин winws.exe и драйвер WinDivert - их нужно внести в
; исключения силами IT, иначе кнопка «Включить» будет молча не работать.
;
; Сборка:
;   powershell -ExecutionPolicy Bypass -File scripts\build_installer.ps1

#define AppName        "net67"
#define AppPublisher   "net67"
#define AppExeName     "net67.exe"
#define AppId          "{{9E5A2C41-7B3D-4F18-9A66-2D8C4E7F1B05}"

; Версию подставляет build_installer.ps1 из src\config\build_info.py.
#ifndef AppVersion
  #define AppVersion "1.0.0.0"
#endif

; Корень артефакта. Переопределяется ключом /DSourceDir=...
#ifndef SourceDir
  #define SourceDir "..\artifact"
#endif

[Setup]
AppId={#AppId}
AppName={#AppName}
AppVersion={#AppVersion}
AppVerName={#AppName} {#AppVersion}
AppPublisher={#AppPublisher}
VersionInfoVersion={#AppVersion}
VersionInfoProductName={#AppName}

DefaultDirName={autopf}\{#AppName}
DefaultGroupName={#AppName}
DisableProgramGroupPage=yes
DisableDirPage=no
AllowNoIcons=yes

; WinDivert - драйвер режима ядра, ставить и запускать его может только
; администратор. Без этого «Включить» не сработает, поэтому просим права
; сразу, а не в середине работы.
PrivilegesRequired=admin
ArchitecturesInstallIn64BitMode=x64compatible
ArchitecturesAllowed=x64compatible
MinVersion=10.0

OutputDir=output
OutputBaseFilename=net67-setup-{#AppVersion}
SetupIconFile={#SourceDir}\ico\net67.ico
UninstallDisplayIcon={app}\_internal\{#AppExeName}
UninstallDisplayName={#AppName}

Compression=lzma2/max
SolidCompression=yes
; Мьютекс всё время работы установщика. net67, открытый вручную посреди
; установки, видит его и сразу выходит, не держа файлы (main/shell.py,
; _respect_running_setup): раньше открытая программа срывала замену
; файлов молча — /SUPPRESSMSGBOXES.
SetupMutex=net67SetupRunning,Global\net67SetupRunning
CloseApplications=yes
CloseApplicationsFilter=*.exe,*.dll
RestartApplications=no

; Внешний вид и тексты окна — отдельным файлом, см. look.iss.
#include "look.iss"

[Languages]
Name: "russian"; MessagesFile: "compiler:Languages\Russian.isl"

[Tasks]
; Автозапуска здесь нет намеренно: про него спрашивает сама программа, в
; экскурсии первого запуска, и там же его включает. Два вопроса об одном
; и том же — в установщике и через минуту в программе — владелец убрал.
Name: "desktopicon"; Description: "Создать ярлык на рабочем столе"; GroupDescription: "Ярлыки:"
Name: "startmenuicon"; Description: "Создать ярлык в меню «Пуск»"; GroupDescription: "Ярлыки:"

[Files]
; Артефакт копируется целиком, одной строкой.
;
; Перечисление папок по одной уже подвело: windivert.filter — это папка с
; наборами фильтров, а не файл, и компилятор встал на «Source file ... does
; not exist». Любая новая папка в артефакте так же молча не доехала бы до
; установленной программы.
;
; Пользовательские папки исключены явно. Полагаться на то, что в
; артефакте они пустые, нельзя: приложение запускают прямо оттуда —
; из artifact\_internal\net67.exe — и оно пишет туда свои настройки.
; Один такой запуск, и установщик разослал бы двадцати менеджерам чужой
; settings.json поверх их собственного.
Source: "{#SourceDir}\*"; DestDir: "{app}"; \
  Excludes: "_internal,_internal\*,logs\*,tmp\*,settings\*,lists\user\*,presets\winws1\*,presets\winws2\*,user\dnscrypt\*,user\orchestra\*"; \
  Flags: ignoreversion recursesubdirs createallsubdirs

; Рабочая версия остаётся на месте до проверки полной распаковки.
Source: "{#SourceDir}\_internal\*"; DestDir: "{app}\_internal.new"; Flags: ignoreversion recursesubdirs createallsubdirs

; Лежит рядом с приложением: деинсталлятор зовёт его до удаления файлов.
Source: "clear_hosts.ps1"; DestDir: "{app}\tools"; Flags: ignoreversion
; Снимает службу шифрованного DNS и возвращает адаптерам автоматический DNS.
Source: "remove_dnscrypt.ps1"; DestDir: "{app}\tools"; Flags: ignoreversion

[Dirs]
; Папки, куда приложение пишет само. Создаём пустыми, чтобы первый запуск
; не спотыкался о права на создание каталога в Program Files.
Name: "{app}\presets\winws1"; Permissions: users-modify
Name: "{app}\presets\winws2"; Permissions: users-modify
Name: "{app}\lists\user";     Permissions: users-modify
Name: "{app}\settings";       Permissions: users-modify
Name: "{app}\logs";           Permissions: users-modify
Name: "{app}\tmp";            Permissions: users-modify

[InstallDelete]
; Мусор прошлой версии. Пользовательские папки в списке отсутствуют
; намеренно: пресеты, списки и настройки переживают обновление.
Type: filesandordirs; Name: "{app}\_internal.new"
Type: filesandordirs; Name: "{app}\tmp"
Type: files;          Name: "{app}\logs\*.log"

[UninstallDelete]
; После переименования распакованных файлов журнал Inno знает только .new.
Type: filesandordirs; Name: "{app}\_internal"
Type: filesandordirs; Name: "{app}\_internal.new"
Type: filesandordirs; Name: "{app}\_internal.old"

[Icons]
; Ярлыки меню «Пуск» — по отметке на странице ярлыков. Отметка стоит по
; умолчанию, и при обновлении старой версии, где такого пункта не было,
; ярлыки остаются.
Name: "{group}\{#AppName}";        Filename: "{app}\_internal\{#AppExeName}"; WorkingDir: "{app}\_internal"; Tasks: startmenuicon
Name: "{group}\Удалить {#AppName}"; Filename: "{uninstallexe}"; Tasks: startmenuicon
Name: "{autodesktop}\{#AppName}";  Filename: "{app}\_internal\{#AppExeName}"; WorkingDir: "{app}\_internal"; Tasks: desktopicon

[Run]
; Приложение стартует ТОЛЬКО из _internal: путь проверяет
; resolve_application_root() в config\runtime_layout.py.
;
; shellexec обязателен. net67.exe собран с манифестом
; requireAdministrator, а галочка «Запустить» на последней странице
; выполняется в контексте обычного пользователя. Обычный CreateProcess
; такой файл запустить не может и возвращает «недостаточно прав» —
; именно это и видел человек сразу после установки. ShellExecute умеет
; поднять UAC-запрос и запустить программу как надо.
;
; --after-update нужен и здесь. Галочка срабатывает, пока установщик ещё
; держит свой мьютекс (SetupMutex), а net67 без флага принимает такой
; запуск за ручной посреди установки и выходит: «Идёт установка
; обновления — этот запуск выходит». Так галочка «Запустить» с 0.13 ничего
; не открывала. С флагом программа дожидается конца установки.
Filename: "{app}\_internal\{#AppExeName}"; Parameters: "--after-update"; Description: "Запустить {#AppName}"; \
  WorkingDir: "{app}\_internal"; Flags: nowait postinstall skipifsilent shellexec; Check: CanLaunchInstalledRuntime

[UninstallRun]
; Порядок важен: сначала останавливаем то, что держит файлы, потом
; удаляем. Драйвер в ядре не даст стереть свой .sys, пока запущен.
;
; Задача планировщика.
Filename: "schtasks.exe"; Parameters: "/Delete /F /TN ""net67 Autostart"""; Flags: runhidden; RunOnceId: "DelAutostartTask"

; Служба Telegram-прокси от старых версий. Модуль, который её ставил
; (telegram_proxy\service.py), удалён вместе с переходом на прокси из
; zapret; снимаем на случай, если служба где-то осталась.
Filename: "sc.exe"; Parameters: "stop net67TelegramProxy";   Flags: runhidden; RunOnceId: "StopTgProxy"
Filename: "sc.exe"; Parameters: "delete net67TelegramProxy"; Flags: runhidden; RunOnceId: "DelTgProxy"

; Процессы движка. taskkill не ругается фатально, если процесса нет.
Filename: "taskkill.exe"; Parameters: "/F /IM net67.exe /IM winws.exe /IM winws2.exe /IM amneziawg.exe"; Flags: runhidden; RunOnceId: "KillEngine"

; Драйвер WinDivert. Имена совпадают с _WINDIVERT_DRIVER_SERVICE_NAMES
; в приложении: движок переименовывает драйвер, чтобы обойти блокировки
; по имени службы, поэтому вариантов несколько.
Filename: "sc.exe"; Parameters: "stop Monkey";        Flags: runhidden; RunOnceId: "StopMonkey"
Filename: "sc.exe"; Parameters: "delete Monkey";      Flags: runhidden; RunOnceId: "DelMonkey"
Filename: "sc.exe"; Parameters: "stop Monkey64";      Flags: runhidden; RunOnceId: "StopMonkey64"
Filename: "sc.exe"; Parameters: "delete Monkey64";    Flags: runhidden; RunOnceId: "DelMonkey64"
Filename: "sc.exe"; Parameters: "stop WinDivert";     Flags: runhidden; RunOnceId: "StopWinDivert"
Filename: "sc.exe"; Parameters: "delete WinDivert";   Flags: runhidden; RunOnceId: "DelWinDivert"
Filename: "sc.exe"; Parameters: "stop WinDivert14";   Flags: runhidden; RunOnceId: "StopWinDivert14"
Filename: "sc.exe"; Parameters: "delete WinDivert14"; Flags: runhidden; RunOnceId: "DelWinDivert14"
Filename: "sc.exe"; Parameters: "stop WinDivert64";   Flags: runhidden; RunOnceId: "StopWinDivert64"
Filename: "sc.exe"; Parameters: "delete WinDivert64"; Flags: runhidden; RunOnceId: "DelWinDivert64"

[Code]

var
  RuntimeSwapSucceeded: Boolean;

{ ---------------------------------------------------------------- }
{ Установка                                                        }
{ ---------------------------------------------------------------- }

{ Останавливает всё, что держит файлы установки.

  Без этого обновление поверх работающего net67 падает на
  exe\Monkey64.sys: WinDivert - драйвер режима ядра, и пока он загружен,
  Windows держит его файл открытым. Закрытие окна драйвер не выгружает. }
procedure StopRunningEngine();
var
  ResultCode: Integer;
  Names: array[0..4] of String;
  I: Integer;
begin
  Exec(ExpandConstant('{sys}\taskkill.exe'),
       '/F /IM net67.exe /IM winws.exe /IM winws2.exe /IM amneziawg.exe',
       '', SW_HIDE, ewWaitUntilTerminated, ResultCode);

  Names[0] := 'Monkey';
  Names[1] := 'Monkey64';
  Names[2] := 'WinDivert';
  Names[3] := 'WinDivert14';
  Names[4] := 'WinDivert64';
  for I := 0 to 4 do
  begin
    Exec(ExpandConstant('{sys}\sc.exe'), 'stop ' + Names[I], '', SW_HIDE,
         ewWaitUntilTerminated, ResultCode);
    Exec(ExpandConstant('{sys}\sc.exe'), 'delete ' + Names[I], '', SW_HIDE,
         ewWaitUntilTerminated, ResultCode);
  end;

  { Диспетчер служб отпускает файл не сразу после delete. }
  Sleep(2000);
end;

{ Запуск из программы при автообновлении: updater/update_pipeline.py
  передаёт /AUTOUPDATE. }
function IsAutoUpdate(): Boolean;
var
  I: Integer;
begin
  Result := False;
  for I := 1 to ParamCount do
    if CompareText(ParamStr(I), '/AUTOUPDATE') = 0 then
    begin
      Result := True;
      Exit;
    end;
end;

function CanLaunchInstalledRuntime(): Boolean;
begin
  Result := RuntimeSwapSucceeded and not IsAutoUpdate();
end;

{ При обновлении из программы окно установки видно (/SILENT): человек
  видит, что идёт установка, а не гадает, куда делась программа. Кнопок
  и вопросов в нём нет, поэтому подпись говорит главное: ждать и ничего
  не делать. }
procedure CurPageChanged(CurPageID: Integer);
begin
  if (CurPageID = wpInstalling) and IsAutoUpdate() then
  begin
    WizardForm.PageNameLabel.Caption := 'Обновление net67';
    WizardForm.PageDescriptionLabel.Caption :=
      'Программа откроется сама, когда установка закончится.';
  end;
end;

function RuntimeDirectoryContainsExe(const Directory: String): Boolean;
begin
  Result := FileExists(AddBackslash(Directory) + '{#AppExeName}');
end;

function TryRenameRuntimeDirectory(const Source, Destination: String): Boolean;
var Attempt: Integer;
begin
  Result := False;
  for Attempt := 1 to 10 do
  begin
    if RenameFile(Source, Destination) then
    begin
      Result := True;
      Exit;
    end;
    Sleep(100);
  end;
end;

function TryRemoveRuntimeDirectory(const Directory: String): Boolean;
var Attempt: Integer;
begin
  Result := True;
  if not DirExists(Directory) then Exit;
  Result := False;
  for Attempt := 1 to 10 do
  begin
    if DelTree(Directory, True, True, True) then
    begin
      Result := True;
      Exit;
    end;
    Sleep(100);
  end;
end;

function CommitRuntimeSwap(var FailureReason: String): Boolean;
var LiveDir, StagingDir, BackupDir: String; HadPrevious: Boolean;
begin
  Result := False;
  LiveDir := ExpandConstant('{app}\_internal');
  StagingDir := ExpandConstant('{app}\_internal.new');
  BackupDir := ExpandConstant('{app}\_internal.old');
  if not RuntimeDirectoryContainsExe(StagingDir) then
  begin
    FailureReason := 'Новая версия распакована не полностью.';
    Exit;
  end;
  HadPrevious := DirExists(LiveDir);
  { Старую резервную копию можно снять только при наличии рабочей версии. }
  if HadPrevious then
  begin
    if DirExists(BackupDir) and not RuntimeDirectoryContainsExe(LiveDir) then
    begin
      FailureReason := 'Рабочая версия повреждена. Резервная копия сохранена.';
      Exit;
    end;
    if not TryRemoveRuntimeDirectory(BackupDir) then
    begin
      FailureReason := 'Не удалось освободить папку резервной копии.';
      Exit;
    end;
    if not TryRenameRuntimeDirectory(LiveDir, BackupDir) then
    begin
      FailureReason := 'Не удалось сохранить рабочую версию. Закройте net67.';
      Exit;
    end;
  end;
  if not TryRenameRuntimeDirectory(StagingDir, LiveDir) then
  begin
    if HadPrevious and not TryRenameRuntimeDirectory(BackupDir, LiveDir) then
      FailureReason := 'Не удалось переключить версию. Рабочая копия сохранена в _internal.old.'
    else
      FailureReason := 'Не удалось переключить версию. Прежняя версия сохранена.';
    Exit;
  end;
  if not RuntimeDirectoryContainsExe(LiveDir) then
  begin
    TryRemoveRuntimeDirectory(LiveDir);
    if HadPrevious and not TryRenameRuntimeDirectory(BackupDir, LiveDir) then
      FailureReason := 'Не удалось восстановить прежнюю версию. Она сохранена в _internal.old.'
    else
      FailureReason := 'Новая версия не прошла проверку. Прежняя версия восстановлена.';
    Exit;
  end;
  Result := True;
  { Неудачная уборка не отменяет успешное переключение; копия остаётся. }
  if HadPrevious then TryRemoveRuntimeDirectory(BackupDir);
end;

function PrepareToInstall(var NeedsRestart: Boolean): String;
var LiveDir, BackupDir: String;
begin
  Result := '';
  StopRunningEngine();
  LiveDir := ExpandConstant('{app}\_internal');
  BackupDir := ExpandConstant('{app}\_internal.old');
  { Восстанавливаем прерванное переключение до удаления остатков .new. }
  if not DirExists(LiveDir) and DirExists(BackupDir) then
    if not TryRenameRuntimeDirectory(BackupDir, LiveDir) then
      Result := 'Не удалось восстановить прежнюю версию из _internal.old.';
end;

procedure CurStepChanged(CurStep: TSetupStep);
var FailureReason: String; LaunchError: Integer;
begin
  if CurStep = ssPostInstall then
  begin
    RuntimeSwapSucceeded := CommitRuntimeSwap(FailureReason);
    if not RuntimeSwapSucceeded then
    begin
      { Распаковка уже отмечена в журнале как успешная, но версия не сменилась. }
      RaiseException(FailureReason);
      Exit;
    end;
    { Обычные действия [Run] уже выполнены к этому моменту. Если открыть
      приложение там, старая версия удержит папку и сорвёт её замену. }
    if IsAutoUpdate() then
      if not ShellExec('', ExpandConstant('{app}\_internal\{#AppExeName}'),
        '--after-update', ExpandConstant('{app}\_internal'),
        SW_SHOWNORMAL, ewNoWait, LaunchError) then
        Log('Не удалось открыть новую версию net67. Код: ' + IntToStr(LaunchError));
  end;
end;

{ Inno уже считает распаковку успешной, даже если на шаге ssPostInstall
  не удалось заменить папку программы. Тихой установке нужен код ошибки. }
function GetCustomSetupExitCode: Integer;
begin
  if RuntimeSwapSucceeded then
    Result := 0
  else
    Result := 67;
end;

{ ---------------------------------------------------------------- }
{ Удаление                                                         }
{ ---------------------------------------------------------------- }

procedure CurUninstallStepChanged(CurUninstallStep: TUninstallStep);
var
  ResultCode: Integer;
  ScriptPath: String;
begin
  { usUninstall - файлы приложения ещё на диске. Спрашиваем и чистим
    hosts именно здесь: после удаления звать будет нечего. }
  if CurUninstallStep = usUninstall then
  begin
    { Шифрованный DNS (src\dns\local_proxy.py) - раньше всего и без
      вопроса: адаптер, оставленный на 127.0.0.1 без службы, - это
      компьютер без интернета сразу после удаления. Служба работает из
      папки user\dnscrypt установки, поэтому снимаем её, пока файлы
      на месте. }
    ScriptPath := ExpandConstant('{app}\tools\remove_dnscrypt.ps1');
    if FileExists(ScriptPath) then
      Exec(ExpandConstant('{sys}\WindowsPowerShell\v1.0\powershell.exe'),
           '-NoProfile -ExecutionPolicy Bypass -File "' + ScriptPath + '"',
           '', SW_HIDE, ewWaitUntilTerminated, ResultCode);

    ScriptPath := ExpandConstant('{app}\tools\clear_hosts.ps1');
    if FileExists(ScriptPath) then
    begin
      if MsgBox('Удалить записи net67 из файла hosts?' + #13#10 + #13#10 +
                'Если оставить, сайты продолжат ходить через прописанные ' +
                'адреса. Ваши собственные записи в hosts не пострадают ' +
                'в любом случае.',
                mbConfirmation, MB_YESNO) = IDYES then
      begin
        Exec(ExpandConstant('{sys}\WindowsPowerShell\v1.0\powershell.exe'),
             '-NoProfile -ExecutionPolicy Bypass -File "' + ScriptPath + '"',
             '', SW_HIDE, ewWaitUntilTerminated, ResultCode);
        if ResultCode <> 0 then
          MsgBox('Не удалось очистить hosts автоматически.' + #13#10 +
                 'Файл: %SystemRoot%\System32\drivers\etc\hosts' + #13#10 +
                 'Удалите блок между строками net67:hosts managed begin и end.',
                 mbInformation, MB_OK);
      end;
    end;
  end;

  if CurUninstallStep = usPostUninstall then
    MsgBox('Программа удалена.' + #13#10 + #13#10 +
           'Настройки, пресеты и списки остались в папке установки — ' +
           'при повторной установке они подхватятся. Если нужно убрать ' +
           'всё, удалите папку целиком.',
           mbInformation, MB_OK);
end;
