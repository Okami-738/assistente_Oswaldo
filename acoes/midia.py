import os
import time
import asyncio
import subprocess
import webbrowser
import urllib.parse

from discord_bot import enviar_pv


def _gerenciar_opera(fechar_youtube=False, mover_monitor_1=False, monitor_1=None):
    fechar_flag = "$true" if fechar_youtube else "$false"
    mover_flag = "$true" if mover_monitor_1 else "$false"
    left = monitor_1["left"] if monitor_1 else 0
    top = monitor_1["top"] if monitor_1 else 0

    ps_script = f"""
    Add-Type -AssemblyName UIAutomationClient
    Add-Type -AssemblyName UIAutomationTypes
    Add-Type -AssemblyName System.Windows.Forms

    Add-Type @"
    using System;
    using System.Runtime.InteropServices;
    public class Win32Helper {{
        [DllImport("user32.dll")] public static extern bool ShowWindow(IntPtr hWnd, int nCmdShow);
        [DllImport("user32.dll")] public static extern bool SetWindowPos(IntPtr hWnd, IntPtr hWndInsertAfter, int X, int Y, int cx, int cy, uint uFlags);
        [DllImport("user32.dll")] public static extern bool SetForegroundWindow(IntPtr hWnd);
        [DllImport("user32.dll")] public static extern IntPtr GetForegroundWindow();
        [DllImport("user32.dll")] public static extern uint GetWindowThreadProcessId(IntPtr hWnd, out uint lpdwProcessId);
        [DllImport("kernel32.dll")] public static extern uint GetCurrentThreadId();
        [DllImport("user32.dll")] public static extern bool AttachThreadInput(uint idAttach, uint idAttachTo, bool fAttach);

        public static void ForceFocus(IntPtr hWnd) {{
            IntPtr fg = GetForegroundWindow();
            uint dummy;
            uint fgThread = GetWindowThreadProcessId(fg, out dummy);
            uint curThread = GetCurrentThreadId();
            if (fgThread != curThread) AttachThreadInput(fgThread, curThread, true);
            SetForegroundWindow(hWnd);
            if (fgThread != curThread) AttachThreadInput(fgThread, curThread, false);
        }}
    }}
"@

    $operaProcs = Get-Process -Name "opera" -ErrorAction SilentlyContinue
    if (-not $operaProcs) {{ exit }}
    $operaPids = $operaProcs.Id

    $root = [System.Windows.Automation.AutomationElement]::RootElement
    $condWin = New-Object System.Windows.Automation.PropertyCondition(
        [System.Windows.Automation.AutomationElement]::ClassNameProperty, "Chrome_WidgetWin_1"
    )
    $janelas = $root.FindAll([System.Windows.Automation.TreeScope]::Children, $condWin)

    $condTab = New-Object System.Windows.Automation.PropertyCondition(
        [System.Windows.Automation.AutomationElement]::ControlTypeProperty,
        [System.Windows.Automation.ControlType]::TabItem
    )

    if ({fechar_flag}) {{
        foreach ($win in $janelas) {{
            if ($operaPids -contains $win.Current.ProcessId) {{
                $hwnd = [IntPtr]$win.Current.NativeWindowHandle
                if ($hwnd -eq [IntPtr]::Zero) {{ continue }}

                $tabs = $win.FindAll([System.Windows.Automation.TreeScope]::Descendants, $condTab)
                for ($i = $tabs.Count - 1; $i -ge 0; $i--) {{
                    $tab = $tabs[$i]
                    if ($tab.Current.Name -match "YouTube") {{
                        try {{
                            [Win32Helper]::ForceFocus($hwnd)
                            Start-Sleep -Milliseconds 80
                            $sel = $tab.GetCurrentPattern([System.Windows.Automation.SelectionItemPattern]::Pattern)
                            $sel.Select()
                            Start-Sleep -Milliseconds 80
                            [System.Windows.Forms.SendKeys]::SendWait("^w")
                            Start-Sleep -Milliseconds 120
                        }} catch {{}}
                    }}
                }}
            }}
        }}
    }}

    if ({mover_flag}) {{
        $alvoHwnd = [IntPtr]::Zero
        foreach ($p in $operaProcs) {{
            if ($p.MainWindowHandle -ne [IntPtr]::Zero) {{
                $alvoHwnd = $p.MainWindowHandle
                break
            }}
        }}
        if ($alvoHwnd -eq [IntPtr]::Zero) {{
            foreach ($win in $janelas) {{
                if ($operaPids -contains $win.Current.ProcessId -and $win.Current.NativeWindowHandle -ne 0) {{
                    $alvoHwnd = [IntPtr]$win.Current.NativeWindowHandle
                    break
                }}
            }}
        }}

        if ($alvoHwnd -ne [IntPtr]::Zero) {{
            [Win32Helper]::ShowWindow($alvoHwnd, 9)
            Start-Sleep -Milliseconds 150
            [Win32Helper]::SetWindowPos($alvoHwnd, [IntPtr]::Zero, ({left} + 50), ({top} + 50), 0, 0, 0x0001 -bor 0x0004)
            Start-Sleep -Milliseconds 150
            [Win32Helper]::ShowWindow($alvoHwnd, 3)
            [Win32Helper]::ForceFocus($alvoHwnd)
            Start-Sleep -Milliseconds 200

            [System.Windows.Forms.SendKeys]::SendWait("{{ESC}}")
            Start-Sleep -Milliseconds 100
            [System.Windows.Forms.SendKeys]::SendWait("f")
        }}
    }}
    """
    subprocess.run(
        ["powershell", "-NoProfile", "-WindowStyle", "Hidden", "-Command", ps_script],
        creationflags=0x08000000
    )


def acao_assistir_youtube(url):
    import mss

    url = url.strip("<>").strip()
    if not url.startswith(("http://", "https://")):
        url = "https://" + url

    print(f"[YouTube] Fechando guias do YouTube no Opera e abrindo: {url}")

    _gerenciar_opera(fechar_youtube=True)
    time.sleep(0.3)

    webbrowser.open(url)
    time.sleep(4.5)

    with mss.mss() as sct:
        telas = sct.monitors[1:] if len(sct.monitors) > 1 else sct.monitors
        if len(telas) >= 2:
            telas[0], telas[1] = telas[1], telas[0]
        monitor_1 = telas[0]

    _gerenciar_opera(mover_monitor_1=True, monitor_1=monitor_1)


def acao_tocar_spotify(musica):
    from spotapi import Public

    musica = musica.strip().rstrip("?.!")
    print(f"[Spotify] Buscando via SpotAPI: {musica}")

    try:
        resultados = asyncio.run(Public.search(musica, types="track", limit=1))
        if not resultados.tracks:
            enviar_pv(f"⚠️ Não encontrei nenhuma música para: `{musica}`")
            return

        faixa = resultados.tracks[0]
        nome_exato = faixa.name
        try:
            artista = faixa.artists[0].name
        except Exception:
            artista = ""

        track_uri = getattr(faixa, "uri", None)
        if not track_uri and getattr(faixa, "id", None):
            track_uri = f"spotify:track:{faixa.id}"

        print(f"[Spotify] Encontrado: {nome_exato} - {artista} ({track_uri or 'sem URI'})")

    except Exception as e:
        enviar_pv(f"⚠️ Erro ao buscar música no SpotAPI: `{e}`")
        return

    check = subprocess.run(
        ["tasklist", "/fi", "imagename eq Spotify.exe"],
        capture_output=True,
        creationflags=0x08000000
    )
    if b"Spotify.exe" not in (check.stdout or b""):
        os.startfile("spotify:")
        time.sleep(4.5)

    # Abre direto a página da faixa (botão Play fixo); se não houver ID, cai na busca
    if track_uri:
        os.startfile(track_uri)
    else:
        termo_busca = f"{nome_exato} {artista}".strip()
        query = urllib.parse.quote(termo_busca)
        os.startfile(f"spotify:search:{query}")

    time.sleep(2.5)

    ps_script = r"""
    Add-Type -AssemblyName UIAutomationClient
    Add-Type -AssemblyName UIAutomationTypes

    Add-Type @"
    using System;
    using System.Threading;
    using System.Runtime.InteropServices;
    public class SpotifyWin {
        [DllImport("user32.dll")] public static extern bool ShowWindow(IntPtr hWnd, int nCmdShow);
        [DllImport("user32.dll")] public static extern bool IsIconic(IntPtr hWnd);
        [DllImport("user32.dll")] public static extern bool SetForegroundWindow(IntPtr hWnd);
        [DllImport("user32.dll")] public static extern IntPtr GetForegroundWindow();
        [DllImport("user32.dll")] public static extern uint GetWindowThreadProcessId(IntPtr hWnd, out uint lpdwProcessId);
        [DllImport("kernel32.dll")] public static extern uint GetCurrentThreadId();
        [DllImport("user32.dll")] public static extern bool AttachThreadInput(uint idAttach, uint idAttachTo, bool fAttach);
        [DllImport("user32.dll")] public static extern bool SetCursorPos(int X, int Y);
        [DllImport("user32.dll")] public static extern void mouse_event(uint dwFlags, int dx, int dy, int dwData, UIntPtr dwExtraInfo);

        public static void ForceFocus(IntPtr hWnd) {
            IntPtr fg = GetForegroundWindow();
            uint dummy;
            uint fgThread = GetWindowThreadProcessId(fg, out dummy);
            uint curThread = GetCurrentThreadId();
            if (fgThread != curThread) AttachThreadInput(fgThread, curThread, true);
            SetForegroundWindow(hWnd);
            if (fgThread != curThread) AttachThreadInput(fgThread, curThread, false);
        }

        public static void ClickAt(int x, int y) {
            SetCursorPos(x, y);
            Thread.Sleep(45);
            mouse_event(0x0002, 0, 0, 0, UIntPtr.Zero);
            Thread.Sleep(25);
            mouse_event(0x0004, 0, 0, 0, UIntPtr.Zero);
        }
    }
"@

    $proc = Get-Process -Name "Spotify" -ErrorAction SilentlyContinue | Where-Object { $_.MainWindowHandle -ne [IntPtr]::Zero } | Select-Object -First 1
    if (-not $proc) { exit }

    $hwnd = $proc.MainWindowHandle
    if ([SpotifyWin]::IsIconic($hwnd)) {
        [SpotifyWin]::ShowWindow($hwnd, 9)
        Start-Sleep -Milliseconds 300
    }
    [SpotifyWin]::ForceFocus($hwnd)
    Start-Sleep -Milliseconds 300

    $win = [System.Windows.Automation.AutomationElement]::FromHandle($hwnd)
    $winRect = $win.Current.BoundingRectangle

    $minX = $winRect.Left + ($winRect.Width * 0.18)
    $minY = $winRect.Top + 100
    $maxY = $winRect.Bottom - 95

    $tituloEscapado = [regex]::Escape($env:SPOTIFY_TRACK_NAME)

    $condBtn = New-Object System.Windows.Automation.PropertyCondition(
        [System.Windows.Automation.AutomationElement]::ControlTypeProperty,
        [System.Windows.Automation.ControlType]::Button
    )
    $botoes = $win.FindAll([System.Windows.Automation.TreeScope]::Descendants, $condBtn)

    $candidatos = @()
    foreach ($btn in $botoes) {
        if ($btn.Current.IsOffscreen) { continue }
        $r = $btn.Current.BoundingRectangle
        if ($r.Width -le 0 -or $r.Left -le $minX -or $r.Top -le $minY -or $r.Bottom -ge $maxY) { continue }

        $nome = $btn.Current.Name
        $ehBotaoVerdeTopo = ($r.Width -ge 40 -and $r.Height -ge 40 -and $r.Top -lt ($winRect.Top + 520) -and $nome -match "^(Tocar|Reproduzir|Play)(\s|$)")
        $ehMusicaExata = ($nome -match "^(Tocar|Reproduzir|Play)\s+$tituloEscapado(?![\wÀ-ÿ])")

        if ($ehBotaoVerdeTopo -or $ehMusicaExata) {
            $candidatos += $btn
        }
    }

    $alvo = $candidatos | Sort-Object { $_.Current.BoundingRectangle.Top } | Select-Object -First 1

    if ($alvo) {
        $br = $alvo.Current.BoundingRectangle
        $bx = [int]($br.Left + ($br.Width / 2))
        $by = [int]($br.Top + ($br.Height / 2))
        [SpotifyWin]::ClickAt($bx, $by)
    }
    """
    env = os.environ.copy()
    env["SPOTIFY_TRACK_NAME"] = nome_exato

    subprocess.run(
        ["powershell", "-NoProfile", "-WindowStyle", "Hidden", "-Command", ps_script],
        env=env,
        creationflags=0x08000000
    )

    detalhe_artista = f" — *{artista}*" if artista else ""
    enviar_pv(f"🎵 **Tocando no Spotify:** {nome_exato}{detalhe_artista}")