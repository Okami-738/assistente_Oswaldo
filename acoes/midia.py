import os
import time
import asyncio
import subprocess
import webbrowser
import urllib.parse

from discord_bot import enviar_pv, registrar_resposta_contato, obter_origem_canal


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


def acao_tocar_spotify(musica, canal_feedback=None, solicitado_por=None, solicitado_por_id=None):
    import spotipy
    from spotipy.oauth2 import SpotifyOAuth
    from spotipy.exceptions import SpotifyException
    import estado
    from config import (
        SPOTIFY_CLIENT_ID,
        SPOTIFY_CLIENT_SECRET,
        SPOTIFY_REDIRECT_URI,
        SPOTIFY_CACHE_PATH,
    )

    def _responder(texto):
        if canal_feedback and estado.BOT_LOOP:
            asyncio.run_coroutine_threadsafe(canal_feedback.send(texto), estado.BOT_LOOP)
            if solicitado_por_id:
                registrar_resposta_contato(
                    solicitado_por_id,
                    obter_origem_canal(canal_feedback),
                    texto,
                )
        else:
            enviar_pv(texto)

    musica = musica.strip().rstrip("?.!")
    print(f"[Spotify API] Buscando: {musica}")

    try:
        auth_manager = SpotifyOAuth(
            client_id=SPOTIFY_CLIENT_ID,
            client_secret=SPOTIFY_CLIENT_SECRET,
            redirect_uri=SPOTIFY_REDIRECT_URI,
            scope="user-modify-playback-state user-read-playback-state",
            cache_path=SPOTIFY_CACHE_PATH,
            open_browser=True,
        )
        sp = spotipy.Spotify(auth_manager=auth_manager)

        resultados = sp.search(q=musica, type="track", limit=1)
        itens = resultados.get("tracks", {}).get("items", [])
        if not itens:
            _responder(f"⚠️ Não encontrei nenhuma música para: `{musica}`")
            return

        faixa = itens[0]
        nome_exato = faixa["name"]
        track_uri = faixa["uri"]
        artistas = ", ".join(a["name"] for a in faixa.get("artists", []))

        dispositivos = sp.devices().get("devices", [])
        if not dispositivos:
            os.startfile("spotify:")
            for _ in range(10):
                time.sleep(0.8)
                dispositivos = sp.devices().get("devices", [])
                if dispositivos:
                    break

        if not dispositivos:
            _responder("⚠️ O Spotify abriu, mas nenhum dispositivo ativo foi detectado a tempo.")
            return

        escolhido = next(
            (d for d in dispositivos if d.get("is_active")),
            next((d for d in dispositivos if d.get("type") == "Computer"), dispositivos[0])
        )

        sp.start_playback(device_id=escolhido["id"], uris=[track_uri])

        detalhe_artista = f" — *{artistas}*" if artistas else ""
        _responder(f"🎵 **Tocando no Spotify:** {nome_exato}{detalhe_artista}")

        if solicitado_por:
            enviar_pv(f"🎧 **{solicitado_por}** colocou para tocar: {nome_exato}{detalhe_artista}")

    except SpotifyException as e:
        if e.http_status == 403:
            _responder("⚠️ O controle de reprodução da API oficial exige uma conta **Spotify Premium**.")
        else:
            _responder(f"⚠️ Erro na API do Spotify (`{e.http_status}`): `{e.msg}`")
    except Exception as e:
        _responder(f"⚠️ Erro ao tocar no Spotify: `{e}`")