import os
import sys
import re
import time
import subprocess
import ctypes
import webbrowser

from ctypes import wintypes
from urllib.parse import urlparse

from config import PASTA_ATUAL, carregar_programas


def acao_abrir_programa(nome_falado):
    nome_busca = nome_falado.strip().lower().rstrip("?.!")
    programas = carregar_programas()

    if not programas:
        return "⚠️ O arquivo `programas.json` está vazio ou não foi encontrado."

    caminho = programas.get(nome_busca)
    nome_encontrado = nome_busca
    if not caminho:
        nome_sem_espaco = nome_busca.replace(" ", "")
        for chave, valor in programas.items():
            if (
                chave in nome_busca
                or nome_busca in chave
                or chave.replace(" ", "") == nome_sem_espaco
            ):
                caminho = valor
                nome_encontrado = chave
                break

    if not caminho:
        return f"⚠️ Programa **`{nome_busca}`** não encontrado"

    try:
        if os.path.exists(caminho) or re.match(r'^[a-zA-Z0-9_-]+:$', caminho):
            os.startfile(caminho)
        else:
            subprocess.Popen(caminho, shell=True, creationflags=0x08000000)

        print(f"[Sistema] Abrindo programa: {nome_encontrado} -> {caminho}")
        return f" **Abrindo:** `{nome_encontrado}`"
    except Exception as e:
        return f"⚠️ Erro ao abrir **`{nome_encontrado}`**: `{e}`"

def acao_abrir_link(url):
    url = str(url).strip().strip("\"'<>").rstrip(".,;!?")
    if url and not re.match(r"^[a-z][a-z0-9+.-]*://", url, re.IGNORECASE):
        url = "https://" + url
    p = urlparse(url)
    if " " in url or p.scheme not in ("http", "https") or "." not in p.netloc:
        return f"⚠️ Link inválido: `{url}`"
    try:
        exe = os.path.expandvars(carregar_programas().get("navegador", "").strip('"'))
        if exe and os.path.exists(exe):
            subprocess.Popen([exe, url], creationflags=0x08000000)
            via = os.path.basename(exe)
        else:
            webbrowser.open(url)
            via = "navegador padrão"
        print(f"[Sistema] Abrindo link: {url} ({via})")
        return f"🌐 **Abrindo:** <{url}>"
    except Exception as e:
        return f"⚠️ Erro ao abrir o link: `{e}`"

def _medir_cpu_e_gpu_windows():
    class FILETIME(ctypes.Structure):
        _fields_ = [
            ("dwLowDateTime", wintypes.DWORD),
            ("dwHighDateTime", wintypes.DWORD),
        ]

    def _ler_cpu():
        idle, kernel, user = FILETIME(), FILETIME(), FILETIME()
        if not ctypes.windll.kernel32.GetSystemTimes(
            ctypes.byref(idle), ctypes.byref(kernel), ctypes.byref(user)
        ):
            return None
        to_int = lambda ft: (ft.dwHighDateTime << 32) | ft.dwLowDateTime
        return to_int(idle), to_int(kernel), to_int(user)

    pdh = ctypes.windll.pdh
    PDH_HQUERY = ctypes.c_void_p
    PDH_HCOUNTER = ctypes.c_void_p
    PDH_FMT_DOUBLE = 0x00000200
    PDH_MORE_DATA = 0x800007D2

    class PDH_FMT_COUNTERVALUE_DOUBLE(ctypes.Structure):
        _fields_ = [
            ("CStatus", wintypes.DWORD),
            ("doubleValue", ctypes.c_double),
        ]

    class PDH_FMT_COUNTERVALUE_ITEM_W(ctypes.Structure):
        _fields_ = [
            ("szName", wintypes.LPWSTR),
            ("FmtValue", PDH_FMT_COUNTERVALUE_DOUBLE),
        ]

    pdh.PdhOpenQueryW.argtypes = [wintypes.LPCWSTR, ctypes.c_size_t, ctypes.POINTER(PDH_HQUERY)]
    pdh.PdhOpenQueryW.restype = wintypes.DWORD
    pdh.PdhAddEnglishCounterW.argtypes = [PDH_HQUERY, wintypes.LPCWSTR, ctypes.c_size_t, ctypes.POINTER(PDH_HCOUNTER)]
    pdh.PdhAddEnglishCounterW.restype = wintypes.DWORD
    pdh.PdhCollectQueryData.argtypes = [PDH_HQUERY]
    pdh.PdhCollectQueryData.restype = wintypes.DWORD
    pdh.PdhGetFormattedCounterArrayW.argtypes = [
        PDH_HCOUNTER, wintypes.DWORD, ctypes.POINTER(wintypes.DWORD),
        ctypes.POINTER(wintypes.DWORD), ctypes.c_void_p
    ]
    pdh.PdhGetFormattedCounterArrayW.restype = wintypes.DWORD
    pdh.PdhCloseQuery.argtypes = [PDH_HQUERY]
    pdh.PdhCloseQuery.restype = wintypes.DWORD

    h_query = PDH_HQUERY()
    h_counter = PDH_HCOUNTER()
    gpu_ok = False

    if pdh.PdhOpenQueryW(None, 0, ctypes.byref(h_query)) == 0:
        if pdh.PdhAddEnglishCounterW(
            h_query, r"\GPU Engine(*)\Utilization Percentage", 0, ctypes.byref(h_counter)
        ) == 0:
            if pdh.PdhCollectQueryData(h_query) == 0:
                gpu_ok = True

    cpu_t1 = _ler_cpu()
    time.sleep(0.3)
    cpu_t2 = _ler_cpu()

    cpu_uso = None
    if cpu_t1 and cpu_t2:
        idle_diff = cpu_t2[0] - cpu_t1[0]
        total_sys = (cpu_t2[1] - cpu_t1[1]) + (cpu_t2[2] - cpu_t1[2])
        if total_sys > 0:
            cpu_uso = max(0.0, min(100.0, ((total_sys - idle_diff) / total_sys) * 100.0))

    gpu_uso = None
    if gpu_ok:
        try:
            if pdh.PdhCollectQueryData(h_query) == 0:
                buf_size = wintypes.DWORD(0)
                item_count = wintypes.DWORD(0)
                status = pdh.PdhGetFormattedCounterArrayW(
                    h_counter, PDH_FMT_DOUBLE, ctypes.byref(buf_size), ctypes.byref(item_count), None
                )
                if status == PDH_MORE_DATA and buf_size.value > 0:
                    raw_buf = ctypes.create_string_buffer(buf_size.value)
                    status = pdh.PdhGetFormattedCounterArrayW(
                        h_counter, PDH_FMT_DOUBLE, ctypes.byref(buf_size), ctypes.byref(item_count), raw_buf
                    )
                    if status == 0 and item_count.value > 0:
                        items = ctypes.cast(raw_buf, ctypes.POINTER(PDH_FMT_COUNTERVALUE_ITEM_W))
                        por_engine = {}
                        total_geral = 0.0
                        for i in range(item_count.value):
                            item = items[i]
                            if item.FmtValue.CStatus in (0, 1):
                                val = item.FmtValue.doubleValue
                                nome = item.szName or ""
                                if "engtype_" in nome:
                                    eng = nome.split("engtype_", 1)[1]
                                    por_engine[eng] = por_engine.get(eng, 0.0) + val
                                else:
                                    total_geral += val
                        if por_engine:
                            gpu_uso = max(0.0, min(100.0, max(por_engine.values())))
                        else:
                            gpu_uso = max(0.0, min(100.0, total_geral))
        except Exception as e:
            print(f"[ERRO GPU PDH]: {e}")

    if h_query:
        pdh.PdhCloseQuery(h_query)

    return cpu_uso, gpu_uso


def _obter_temp_cpu_afterburner():
    import mmap
    import struct

    for nome_mem in ("MAHMSharedMemory", r"Global\MAHMSharedMemory"):
        try:
            mm_h = mmap.mmap(-1, 32, nome_mem, access=mmap.ACCESS_READ)
            hb = mm_h.read(32)
            mm_h.close()

            if hb[:4] != b"MHAM":
                continue

            _, _, h_size, n_entries, e_size, _, _, _ = struct.unpack("<5Ii2I", hb)
            if n_entries == 0:
                continue

            mm = mmap.mmap(-1, h_size + n_entries * e_size, nome_mem, access=mmap.ACCESS_READ)
            raw = mm.read(h_size + n_entries * e_size)
            mm.close()

            for i in range(n_entries):
                chunk = raw[h_size + i * e_size : h_size + i * e_size + 1324]
                if len(chunk) < 1324:
                    break

                src_n, src_u, loc_n, _, _, val, _, _, _, _, _ = struct.unpack(
                    "<260s260s260s260s260s3f3I", chunk
                )
                nome_orig = src_n.split(b"\x00", 1)[0].decode("latin-1", errors="ignore").strip()
                nome_loc = loc_n.split(b"\x00", 1)[0].decode("latin-1", errors="ignore").strip()
                unidade = src_u.split(b"\x00", 1)[0].decode("latin-1", errors="ignore").strip().lower()

                if abs(val) < 1e10 and 15 <= val <= 115:
                    texto_busca = f"{nome_orig} {nome_loc}".lower()
                    eh_cpu = any(k in texto_busca for k in ("cpu", "tctl", "tdie", "package", "processador"))
                    eh_temp = ("temp" in texto_busca) or ("°c" in unidade) or (unidade == "c")
                    ignorar = any(k in texto_busca for k in ("limit", "limite", "usage", "uso", "clock", "power"))

                    if eh_cpu and eh_temp and not ignorar:
                        return float(val)
        except Exception:
            continue

    return None


def acao_status_sistema():
    class MEMORYSTATUSEX(ctypes.Structure):
        _fields_ = [
            ("dwLength", wintypes.DWORD),
            ("dwMemoryLoad", wintypes.DWORD),
            ("ullTotalPhys", ctypes.c_uint64),
            ("ullAvailPhys", ctypes.c_uint64),
            ("ullTotalPageFile", ctypes.c_uint64),
            ("ullAvailPageFile", ctypes.c_uint64),
            ("ullTotalVirtual", ctypes.c_uint64),
            ("ullAvailVirtual", ctypes.c_uint64),
            ("sullAvailExtendedVirtual", ctypes.c_uint64),
        ]

    segundos_ligado = ctypes.windll.kernel32.GetTickCount64() // 1000
    horas, resto = divmod(segundos_ligado, 3600)
    minutos, _ = divmod(resto, 60)

    mem = MEMORYSTATUSEX()
    mem.dwLength = ctypes.sizeof(MEMORYSTATUSEX)
    ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(mem))
    ram_usada_gb = (mem.ullTotalPhys - mem.ullAvailPhys) / (1024 ** 3)
    ram_total_gb = mem.ullTotalPhys / (1024 ** 3)

    hwnd = ctypes.windll.user32.GetForegroundWindow()
    tamanho = ctypes.windll.user32.GetWindowTextLengthW(hwnd)
    buffer = ctypes.create_unicode_buffer(tamanho + 1)
    ctypes.windll.user32.GetWindowTextW(hwnd, buffer, tamanho + 1)
    janela_ativa = buffer.value.strip() or "Área de Trabalho"

    cpu_uso, gpu_uso = _medir_cpu_e_gpu_windows()
    temp_cpu = _obter_temp_cpu_afterburner()

    cpu_str = f"`{cpu_uso:.0f}%`" if cpu_uso is not None else "`N/D`"
    temp_cpu_str = f"`{temp_cpu:.0f}°C`" if temp_cpu is not None else "`N/D`"
    gpu_str = f"`{gpu_uso:.0f}%`" if gpu_uso is not None else "`N/D`"

    return (
        f"🖥️ **Status do PC**\n"
        f"⏱️ **Ligado há:** `{horas}h {minutos}m`\n"
        f"⚙️ **CPU:** {cpu_str} | 🌡️ **Temp CPU:** {temp_cpu_str}\n"
        f"🎮 **GPU:** {gpu_str} | 🧠 **RAM:** `{ram_usada_gb:.1f} / {ram_total_gb:.1f} GB`\n"
        f"🪟 **Janela ativa:** `{janela_ativa}`"
    )


def acao_desligar():
    print("[Sistema] Agendando desligamento em 16s.")
    subprocess.Popen(["shutdown", "/s", "/t", "16"], creationflags=0x08000000)
    return "🔌 **Desligando o PC em 10 segundos...** Use `cancelar` para abortar."


def acao_cancelar_desligamento():
    print("[Sistema] Desligamento cancelado.")
    subprocess.Popen(["shutdown", "/a"], creationflags=0x08000000)
    return "✅ **Desligamento cancelado!**"


def acao_reiniciar():
    print("[Sistema] Reiniciando processo...")
    sys.stdout.flush()

    script_path = os.path.join(PASTA_ATUAL, "main.pyw")

    # Garante o uso do pythonw.exe (sem janela de console), mesmo se tiver sido iniciado pelo terminal
    executavel = sys.executable
    if executavel.lower().endswith("python.exe"):
        pythonw = executavel[:-10] + "pythonw.exe"
        if os.path.exists(pythonw):
            executavel = pythonw

    cmd = f'timeout /t 2 /nobreak > nul && start "" "{executavel}" "{script_path}"'
    subprocess.Popen(
        cmd,
        shell=True,
        cwd=PASTA_ATUAL,
        creationflags=0x08000000
    )
    os._exit(0)


def acao_modo_energia(modo):
    GUID_ECONOMIA = "a1841308-3541-4fab-bc81-f71556f20b4a"

    def _ativar(guid):
        res = subprocess.run(
            ["powercfg", "/setactive", guid],
            capture_output=True,
            creationflags=0x08000000
        )
        return res.returncode == 0

    try:
        res_lista = subprocess.run(
            ["powercfg", "/list"],
            capture_output=True,
            creationflags=0x08000000
        )
        saida = (res_lista.stdout or b"").decode("cp850", errors="replace")
        planos = re.findall(
            r'([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})\s+\((.+?)\)',
            saida,
            re.IGNORECASE
        )

        if modo == "economia":
            guid_economia = next(
                (g for g, nome in planos if "economia" in nome.lower() or "power saver" in nome.lower()),
                GUID_ECONOMIA
            )
            if _ativar(guid_economia):
                print(f"[Sistema] Energia: Economia de energia ({guid_economia})")
                return "🔋 **Modo de energia:** `Economia de energia`"

        elif modo == "desempenho":
            guid_max = next(
                (g for g, nome in planos if re.search(r'desempenho\s+m.ximo|ultimate', nome, re.IGNORECASE)),
                None
            )
            if guid_max and _ativar(guid_max):
                print(f"[Sistema] Energia: Desempenho Máximo ({guid_max})")
                return "⚡ **Modo de energia:** `Desempenho Máximo`"

            return "⚠️ Plano **Desempenho Máximo** não encontrado ou não pôde ser ativado."

        return "⚠️ Não foi possível alterar o plano de energia."
    except Exception as e:
        return f"⚠️ Erro ao alterar modo de energia: `{e}`"


def _formatar_ram(bytes_ram):
    gb = bytes_ram / (1024 ** 3)
    if gb >= 1.0:
        return f"{gb:.2f} GB"
    mb = bytes_ram / (1024 ** 2)
    return f"{mb:.0f} MB"


def _listar_processos_windows():
    TH32CS_SNAPPROCESS = 0x00000002
    PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
    PROCESS_VM_READ = 0x0010

    class PROCESSENTRY32W(ctypes.Structure):
        _fields_ = [
            ("dwSize", wintypes.DWORD),
            ("cntUsage", wintypes.DWORD),
            ("th32ProcessID", wintypes.DWORD),
            ("th32DefaultHeapID", ctypes.POINTER(ctypes.c_ulong)),
            ("th32ModuleID", wintypes.DWORD),
            ("cntThreads", wintypes.DWORD),
            ("th32ParentProcessID", wintypes.DWORD),
            ("pcPriClassBase", ctypes.c_long),
            ("dwFlags", wintypes.DWORD),
            ("szExeFile", wintypes.WCHAR * 260),
        ]

    class PROCESS_MEMORY_COUNTERS(ctypes.Structure):
        _fields_ = [
            ("cb", wintypes.DWORD),
            ("PageFaultCount", wintypes.DWORD),
            ("PeakWorkingSetSize", ctypes.c_size_t),
            ("WorkingSetSize", ctypes.c_size_t),
            ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
            ("QuotaPagedPoolUsage", ctypes.c_size_t),
            ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
            ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
            ("PagefileUsage", ctypes.c_size_t),
            ("PeakPagefileUsage", ctypes.c_size_t),
        ]

    kernel32 = ctypes.windll.kernel32
    psapi = ctypes.windll.psapi

    kernel32.CreateToolhelp32Snapshot.argtypes = [wintypes.DWORD, wintypes.DWORD]
    kernel32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
    kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel32.OpenProcess.restype = wintypes.HANDLE
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]

    pid_para_exe = {}
    ram_por_exe = {}

    snap = kernel32.CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0)
    if snap == wintypes.HANDLE(-1).value:
        return pid_para_exe, ram_por_exe

    try:
        entry = PROCESSENTRY32W()
        entry.dwSize = ctypes.sizeof(PROCESSENTRY32W)

        if kernel32.Process32FirstW(snap, ctypes.byref(entry)):
            while True:
                pid = entry.th32ProcessID
                exe = entry.szExeFile
                exe_lower = exe.lower()
                pid_para_exe[pid] = exe

                h_proc = kernel32.OpenProcess(
                    PROCESS_QUERY_LIMITED_INFORMATION | PROCESS_VM_READ, False, pid
                )
                if h_proc:
                    try:
                        pmc = PROCESS_MEMORY_COUNTERS()
                        pmc.cb = ctypes.sizeof(PROCESS_MEMORY_COUNTERS)
                        if psapi.GetProcessMemoryInfo(h_proc, ctypes.byref(pmc), pmc.cb):
                            ram_por_exe[exe_lower] = ram_por_exe.get(exe_lower, 0) + pmc.WorkingSetSize
                    finally:
                        kernel32.CloseHandle(h_proc)

                if not kernel32.Process32NextW(snap, ctypes.byref(entry)):
                    break
    finally:
        kernel32.CloseHandle(snap)

    return pid_para_exe, ram_por_exe


def _obter_pids_bandeja():
    user32 = ctypes.windll.user32
    kernel32 = ctypes.windll.kernel32

    WM_USER = 0x0400
    TB_BUTTONCOUNT = WM_USER + 24
    TB_GETBUTTON = WM_USER + 23
    PROCESS_VM_OPERATION = 0x0008
    PROCESS_VM_READ = 0x0010
    MEM_COMMIT = 0x1000
    MEM_RESERVE = 0x2000
    MEM_RELEASE = 0x8000
    PAGE_READWRITE = 0x04

    class TBBUTTON64(ctypes.Structure):
        _fields_ = [
            ("iBitmap", ctypes.c_int),
            ("idCommand", ctypes.c_int),
            ("fsState", ctypes.c_ubyte),
            ("fsStyle", ctypes.c_ubyte),
            ("bReserved", ctypes.c_ubyte * 6),
            ("dwData", ctypes.c_uint64),
            ("iString", ctypes.c_int64),
        ]

    class TRAYDATA(ctypes.Structure):
        _fields_ = [
            ("hwnd", wintypes.HWND),
            ("uID", wintypes.UINT),
            ("uCallbackMessage", wintypes.UINT),
            ("Reserved", wintypes.DWORD * 2),
            ("hIcon", wintypes.HICON),
        ]

    kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel32.OpenProcess.restype = wintypes.HANDLE
    kernel32.VirtualAllocEx.argtypes = [wintypes.HANDLE, wintypes.LPVOID, ctypes.c_size_t, wintypes.DWORD, wintypes.DWORD]
    kernel32.VirtualAllocEx.restype = wintypes.LPVOID
    kernel32.VirtualFreeEx.argtypes = [wintypes.HANDLE, wintypes.LPVOID, ctypes.c_size_t, wintypes.DWORD]
    kernel32.ReadProcessMemory.argtypes = [wintypes.HANDLE, wintypes.LPCVOID, wintypes.LPVOID, ctypes.c_size_t, ctypes.POINTER(ctypes.c_size_t)]
    user32.SendMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
    user32.SendMessageW.restype = ctypes.c_ssize_t

    toolbars = []
    WNDENUMPROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

    def _buscar_toolbars(hwnd, _):
        classe = ctypes.create_unicode_buffer(64)
        user32.GetClassNameW(hwnd, classe, 64)
        if classe.value == "ToolbarWindow32":
            toolbars.append(hwnd)
        return True

    cb_toolbar = WNDENUMPROC(_buscar_toolbars)
    for raiz_nome in ("Shell_TrayWnd", "NotifyIconOverflowWindow"):
        raiz = user32.FindWindowW(raiz_nome, None)
        if raiz:
            user32.EnumChildWindows(raiz, cb_toolbar, 0)

    pids = set()
    for tb in toolbars:
        exp_pid = wintypes.DWORD(0)
        user32.GetWindowThreadProcessId(tb, ctypes.byref(exp_pid))
        if not exp_pid.value:
            continue

        h_exp = kernel32.OpenProcess(PROCESS_VM_OPERATION | PROCESS_VM_READ, False, exp_pid.value)
        if not h_exp:
            continue

        remote_mem = None
        try:
            qtd = user32.SendMessageW(tb, TB_BUTTONCOUNT, 0, 0)
            if qtd <= 0 or qtd > 200:
                continue

            tam_btn = ctypes.sizeof(TBBUTTON64)
            remote_mem = kernel32.VirtualAllocEx(h_exp, None, tam_btn, MEM_COMMIT | MEM_RESERVE, PAGE_READWRITE)
            if not remote_mem:
                continue

            btn = TBBUTTON64()
            tray = TRAYDATA()
            lidos = ctypes.c_size_t(0)

            for i in range(qtd):
                user32.SendMessageW(tb, TB_GETBUTTON, i, remote_mem)
                if kernel32.ReadProcessMemory(h_exp, remote_mem, ctypes.byref(btn), tam_btn, ctypes.byref(lidos)):
                    if btn.dwData:
                        if kernel32.ReadProcessMemory(h_exp, ctypes.c_void_p(btn.dwData), ctypes.byref(tray), ctypes.sizeof(TRAYDATA), ctypes.byref(lidos)):
                            if tray.hwnd:
                                app_pid = wintypes.DWORD(0)
                                user32.GetWindowThreadProcessId(tray.hwnd, ctypes.byref(app_pid))
                                if app_pid.value:
                                    pids.add(app_pid.value)
        finally:
            if remote_mem:
                kernel32.VirtualFreeEx(h_exp, remote_mem, 0, MEM_RELEASE)
            kernel32.CloseHandle(h_exp)

    return pids


def _coletar_programas_abertos():
    user32 = ctypes.windll.user32
    dwmapi = ctypes.windll.dwmapi

    GW_OWNER = 4
    GWL_EXSTYLE = -20
    WS_EX_TOOLWINDOW = 0x00000080
    WS_EX_APPWINDOW = 0x00040000
    DWMWA_CLOAKED = 14

    get_window_long = getattr(user32, "GetWindowLongPtrW", user32.GetWindowLongW)
    get_window_long.argtypes = [wintypes.HWND, ctypes.c_int]
    get_window_long.restype = ctypes.c_ssize_t
    user32.GetWindow.argtypes = [wintypes.HWND, wintypes.UINT]
    user32.GetWindow.restype = wintypes.HWND

    pid_para_exe, ram_por_exe = _listar_processos_windows()
    meu_pid = os.getpid()

    ignorados_sistema = {
        "explorer.exe", "shellexperiencehost.exe", "searchhost.exe",
        "startmenuexperiencehost.exe", "textinputhost.exe", "widgets.exe",
        "lockapp.exe", "securityhealthsystray.exe", "ctfmon.exe",
        "systemsettings.exe", "applicationframehost.exe",
    }

    visiveis_map = {}
    WNDENUMPROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

    def _resolver_uwp(hwnd_frame, pid_padrao):
        pid_real = [pid_padrao]

        def _cb_filho(h_child, _):
            p = wintypes.DWORD(0)
            user32.GetWindowThreadProcessId(h_child, ctypes.byref(p))
            if p.value and p.value != pid_padrao:
                pid_real[0] = p.value
                return False
            return True

        user32.EnumChildWindows(hwnd_frame, WNDENUMPROC(_cb_filho), 0)
        return pid_real[0]

    def _enum_visiveis(hwnd, _):
        if not user32.IsWindowVisible(hwnd):
            return True

        tam = user32.GetWindowTextLengthW(hwnd)
        if tam <= 0:
            return True

        ex_style = get_window_long(hwnd, GWL_EXSTYLE)
        if (ex_style & WS_EX_TOOLWINDOW) and not (ex_style & WS_EX_APPWINDOW):
            return True

        if user32.GetWindow(hwnd, GW_OWNER) and not (ex_style & WS_EX_APPWINDOW):
            return True

        cloaked = wintypes.DWORD(0)
        if dwmapi.DwmGetWindowAttribute(hwnd, DWMWA_CLOAKED, ctypes.byref(cloaked), ctypes.sizeof(cloaked)) == 0:
            if cloaked.value != 0:
                return True

        pid = wintypes.DWORD(0)
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        if not pid.value or pid.value == meu_pid:
            return True

        exe = pid_para_exe.get(pid.value, "")
        if exe.lower() == "applicationframehost.exe":
            pid_uwp = _resolver_uwp(hwnd, pid.value)
            exe = pid_para_exe.get(pid_uwp, exe)

        exe_lower = exe.lower()
        if not exe_lower or exe_lower in ignorados_sistema:
            return True

        buf = ctypes.create_unicode_buffer(tam + 1)
        user32.GetWindowTextW(hwnd, buf, tam + 1)
        titulo = buf.value.strip()

        if exe_lower not in visiveis_map:
            nome_limpo = os.path.splitext(exe)[0]
            if nome_limpo.islower():
                nome_limpo = nome_limpo.capitalize()
            visiveis_map[exe_lower] = {
                "nome": nome_limpo,
                "exe": exe,
                "titulo": titulo,
                "ram": ram_por_exe.get(exe_lower, 0),
            }
        return True

    user32.EnumWindows(WNDENUMPROC(_enum_visiveis), 0)

    bandeja_map = {}
    for pid in _obter_pids_bandeja():
        if pid == meu_pid:
            continue
        exe = pid_para_exe.get(pid, "")
        exe_lower = exe.lower()
        if not exe_lower or exe_lower in ignorados_sistema or exe_lower in visiveis_map:
            continue

        if exe_lower not in bandeja_map:
            nome_limpo = os.path.splitext(exe)[0]
            if nome_limpo.islower():
                nome_limpo = nome_limpo.capitalize()
            bandeja_map[exe_lower] = {
                "nome": nome_limpo,
                "exe": exe,
                "titulo": "",
                "ram": ram_por_exe.get(exe_lower, 0),
            }

    visiveis = sorted(visiveis_map.values(), key=lambda x: x["ram"], reverse=True)
    bandeja = sorted(bandeja_map.values(), key=lambda x: x["ram"], reverse=True)
    return visiveis, bandeja


def acao_listar_abertos():
    visiveis, bandeja = _coletar_programas_abertos()

    if not visiveis and not bandeja:
        return "📭 Nenhum programa aberto encontrado no momento."

    linhas = ["🖥️ **Programas Abertos**"]

    if visiveis:
        linhas.append("\n🪟 **Janelas Visíveis:**")
        for p in visiveis:
            linhas.append(f"• `{p['nome']}` — **{_formatar_ram(p['ram'])}**")

    if bandeja:
        linhas.append("\n📥 **Ícones Ocultos (Bandeja):**")
        for p in bandeja:
            linhas.append(f"• `{p['nome']}` — **{_formatar_ram(p['ram'])}**")

    resposta = "\n".join(linhas)
    if len(resposta) > 1950:
        resposta = resposta[:1950] + "\n..."
    return resposta


def acao_fechar_programa(nome_busca):
    alvo = nome_busca.strip().lower().removesuffix(".exe").strip()
    if not alvo:
        return "⚠️ Informe o nome do programa. Ex: `!fechar opera`"

    programas = carregar_programas()
    if alvo in programas:
        exes = re.findall(r'([^\\/"\s]+\.exe)', programas[alvo], re.IGNORECASE)
        if exes:
            alvo = os.path.splitext(exes[-1])[0].lower()

    protegidos = {
        "explorer", "svchost", "csrss", "wininit", "winlogon",
        "dwm", "lsass", "services", "smss", "system", "registry",
    }
    if alvo in protegidos:
        return f"🚫 Por segurança, não posso encerrar `{alvo}`."

    helpers_para_principal = {
        "steamwebhelper": "steam",
    }
    alvo = helpers_para_principal.get(alvo, alvo)

    pid_para_exe, ram_por_exe = _listar_processos_windows()
    meu_pid = os.getpid()
    visiveis, bandeja = _coletar_programas_abertos()
    todos_abertos = visiveis + bandeja

    correspondencias = [
        p for p in todos_abertos
        if os.path.splitext(p["exe"])[0].lower() == alvo or p["nome"].lower() == alvo
    ]

    if not correspondencias:
        for pid, exe in pid_para_exe.items():
            if pid == meu_pid:
                continue
            base = os.path.splitext(exe)[0].lower()
            if base == alvo and base not in protegidos:
                correspondencias = [{
                    "nome": os.path.splitext(exe)[0].capitalize(),
                    "exe": exe,
                    "titulo": "",
                    "ram": ram_por_exe.get(exe.lower(), 0),
                }]
                break

    if not correspondencias:
        correspondencias = [
            p for p in todos_abertos
            if alvo in os.path.splitext(p["exe"])[0].lower()
            or alvo in p["nome"].lower()
            or (p["titulo"] and alvo in p["titulo"].lower())
        ]

    if not correspondencias:
        exes_encontrados = {}
        for pid, exe in pid_para_exe.items():
            if pid == meu_pid:
                continue
            base = os.path.splitext(exe)[0].lower()
            if base in protegidos:
                continue
            if alvo in base:
                exes_encontrados[exe.lower()] = {
                    "nome": os.path.splitext(exe)[0],
                    "exe": exe,
                    "titulo": "",
                    "ram": ram_por_exe.get(exe.lower(), 0),
                }
        correspondencias = list(exes_encontrados.values())

    if not correspondencias:
        return f"⚠️ Nenhum programa encontrado para **`{nome_busca}`**."

    if len(correspondencias) > 1:
        nomes = ", ".join(f"`{p['nome']}`" for p in correspondencias)
        return f"⚠️ Mais de um programa corresponde a **`{nome_busca}`**: {nomes}. Seja mais específico."

    escolhido = correspondencias[0]
    exe_alvo = escolhido["exe"]

    base_escolhido = os.path.splitext(exe_alvo)[0].lower()
    if base_escolhido in helpers_para_principal:
        exe_alvo = f"{helpers_para_principal[base_escolhido]}.exe"
        escolhido["nome"] = helpers_para_principal[base_escolhido].capitalize()

    pids_fechar = [
        str(pid) for pid, exe in pid_para_exe.items()
        if exe.lower() == exe_alvo.lower() and pid != meu_pid
    ]

    if not pids_fechar:
        return f"⚠️ Não foi possível encerrar **`{escolhido['nome']}`**."

    cmd = ["taskkill", "/F", "/T"]
    for pid_str in pids_fechar:
        cmd.extend(["/PID", pid_str])

    res = subprocess.run(cmd, capture_output=True, creationflags=0x08000000)
    if res.returncode == 0:
        ram_total = escolhido["ram"]
        for helper, principal in helpers_para_principal.items():
            if principal == os.path.splitext(exe_alvo)[0].lower():
                ram_total += ram_por_exe.get(f"{helper}.exe", 0)

        print(f"[Sistema] Programa encerrado: {exe_alvo}")
        return f"✅ **Fechado:** `{escolhido['nome']}` *(RAM liberada: {_formatar_ram(ram_total)})*"

    erro = (res.stderr or res.stdout or b"").decode("cp850", errors="replace").strip()
    return f"⚠️ Não consegui fechar **`{escolhido['nome']}`**: `{erro}`"

def acao_limpar_self_discord(limite=15):
    ps_script = f"""
    Add-Type -AssemblyName UIAutomationClient
    Add-Type -AssemblyName UIAutomationTypes

    Add-Type @"
    using System;
    using System.Threading;
    using System.Runtime.InteropServices;
    public class DiscordClicker {{
        [DllImport("user32.dll")] public static extern bool ShowWindow(IntPtr hWnd, int nCmdShow);
        [DllImport("user32.dll")] public static extern bool IsIconic(IntPtr hWnd);
        [DllImport("user32.dll")] public static extern bool SetForegroundWindow(IntPtr hWnd);
        [DllImport("user32.dll")] public static extern IntPtr GetForegroundWindow();
        [DllImport("user32.dll")] public static extern uint GetWindowThreadProcessId(IntPtr hWnd, out uint lpdwProcessId);
        [DllImport("kernel32.dll")] public static extern uint GetCurrentThreadId();
        [DllImport("user32.dll")] public static extern bool AttachThreadInput(uint idAttach, uint idAttachTo, bool fAttach);
        [DllImport("user32.dll")] public static extern bool SetCursorPos(int X, int Y);
        [DllImport("user32.dll")] public static extern void mouse_event(uint dwFlags, int dx, int dy, int dwData, UIntPtr dwExtraInfo);
        [DllImport("user32.dll")] public static extern void keybd_event(byte bVk, byte bScan, uint dwFlags, UIntPtr dwExtraInfo);

        public static void ForceFocus(IntPtr hWnd) {{
            IntPtr fg = GetForegroundWindow();
            uint dummy;
            uint fgThread = GetWindowThreadProcessId(fg, out dummy);
            uint curThread = GetCurrentThreadId();
            if (fgThread != curThread) AttachThreadInput(fgThread, curThread, true);
            SetForegroundWindow(hWnd);
            if (fgThread != curThread) AttachThreadInput(fgThread, curThread, false);
        }}

        public static void ClickAt(int x, int y) {{
            SetCursorPos(x, y);
            Thread.Sleep(45);
            mouse_event(0x0002, 0, 0, 0, UIntPtr.Zero);
            Thread.Sleep(25);
            mouse_event(0x0004, 0, 0, 0, UIntPtr.Zero);
        }}

        public static void ScrollUp() {{
            mouse_event(0x0800, 0, 0, 600, UIntPtr.Zero);
        }}
    }}
"@

    $proc = Get-Process -Name "Discord" -ErrorAction SilentlyContinue | Where-Object {{ $_.MainWindowHandle -ne [IntPtr]::Zero }} | Select-Object -First 1
    if (-not $proc) {{
        Write-Output "0"
        exit
    }}

    $hwnd = $proc.MainWindowHandle
    if ([DiscordClicker]::IsIconic($hwnd)) {{
        [DiscordClicker]::ShowWindow($hwnd, 9)
        Start-Sleep -Milliseconds 300
    }}
    [DiscordClicker]::ForceFocus($hwnd)
    Start-Sleep -Milliseconds 250

    $win = [System.Windows.Automation.AutomationElement]::FromHandle($hwnd)
    $winRect = $win.Current.BoundingRectangle

    $minY = $winRect.Top + 65
    $maxY = $winRect.Bottom - 75
    $centroX = [int]($winRect.Left + ($winRect.Width * 0.55))
    $centroY = [int]($winRect.Top + ($winRect.Height * 0.5))

    $condItem = New-Object System.Windows.Automation.PropertyCondition(
        [System.Windows.Automation.AutomationElement]::ControlTypeProperty,
        [System.Windows.Automation.ControlType]::ListItem
    )
    $condBtn = New-Object System.Windows.Automation.PropertyCondition(
        [System.Windows.Automation.AutomationElement]::ControlTypeProperty,
        [System.Windows.Automation.ControlType]::Button
    )

    $apagadas = 0
    $scrollSemSucesso = 0

    try {{
        # Mantém Shift pressionado para pular a confirmação de exclusão
        [DiscordClicker]::keybd_event(0x10, 0x2A, 0, [UIntPtr]::Zero)
        Start-Sleep -Milliseconds 80

        while ($apagadas -lt {limite} -and $scrollSemSucesso -lt 5) {{
            $itens = $win.FindAll([System.Windows.Automation.TreeScope]::Descendants, $condItem)
            $visiveis = @()

            foreach ($it in $itens) {{
                if ($it.Current.IsOffscreen) {{ continue }}
                $r = $it.Current.BoundingRectangle
                # Garante margem no topo (+22px) para a barra flutuante de excluir não ficar cortada
                if ($r.Width -gt 120 -and $r.Height -gt 15 -and $r.Top -gt ($minY + 22) -and $r.Bottom -lt ($maxY - 10)) {{
                    $visiveis += $it
                }}
            }}

            $ordenados = $visiveis | Sort-Object {{ $_.Current.BoundingRectangle.Bottom }} -Descending
            $apagouNestaPassada = $false

            foreach ($item in $ordenados) {{
                $r = $item.Current.BoundingRectangle
                $hoverX = [int]($r.Left + 140)
                # Mira na parte inferior do bloco (onde fica o texto da mensagem, ignorando o cabeçalho de horário)
                $hoverY = [int][Math]::Max($minY + 25, [Math]::Min($maxY - 12, $r.Bottom - 12))

                # Pequeno deslocamento antes de posicionar para forçar o Chromium a disparar mouseenter mesmo após colapso de layout
                [DiscordClicker]::SetCursorPos($hoverX - 20, $hoverY)
                Start-Sleep -Milliseconds 35
                [DiscordClicker]::SetCursorPos($hoverX, $hoverY)
                Start-Sleep -Milliseconds 150

                $botoes = $item.FindAll([System.Windows.Automation.TreeScope]::Descendants, $condBtn)
                $btnExcluir = $null

                foreach ($b in $botoes) {{
                    if ($b.Current.IsOffscreen) {{ continue }}
                    if ($b.Current.Name -match "^(Excluir mensagem|Delete Message|Excluir|Delete)$") {{
                        $btnExcluir = $b
                        break
                    }}
                }}

                if ($btnExcluir) {{
                    $br = $btnExcluir.Current.BoundingRectangle
                    if ($br.Width -gt 0 -and $br.Height -gt 0 -and $br.Top -ge $minY) {{
                        $bx = [int]($br.Left + ($br.Width / 2))
                        $by = [int]($br.Top + ($br.Height / 2))

                        [DiscordClicker]::ClickAt($bx, $by)
                        $apagadas++
                        $apagouNestaPassada = $true
                        $scrollSemSucesso = 0
                        Start-Sleep -Milliseconds 280
                        break
                    }}
                }}
            }}

            if (-not $apagouNestaPassada) {{
                $scrollSemSucesso++
                [DiscordClicker]::SetCursorPos($centroX, $centroY)
                Start-Sleep -Milliseconds 50
                [DiscordClicker]::ScrollUp()
                Start-Sleep -Milliseconds 420
            }}
        }}
    }} finally {{
        [DiscordClicker]::keybd_event(0x10, 0x2A, 2, [UIntPtr]::Zero)
    }}

    Write-Output $apagadas
    """

    try:
        res = subprocess.run(
            ["powershell", "-NoProfile", "-WindowStyle", "Hidden", "-Command", ps_script],
            capture_output=True,
            text=True,
            creationflags=0x08000000
        )
        saida = (res.stdout or "").strip().splitlines()
        total = int(saida[-1]) if saida and saida[-1].isdigit() else 0
        print(f"[Discord UI] Mensagens próprias apagadas: {total}")
        return total
    except Exception as e:
        print(f"[ERRO Limpar Self UI]: {e}")
        return -1

_SEGREDOS = re.compile(
    r"AIza[0-9A-Za-z_\-]{30,}"                      # chaves do Gemini
    r"|[\w\-]{23,28}\.[\w\-]{6,7}\.[\w\-]{27,}"     # token de bot do Discord
    r"|key=[^&\s\"']+",                              # ?key=... em URLs
    re.IGNORECASE,
)


def acao_ler_log(linhas=120, filtro=""):
    caminho = os.path.join(PASTA_ATUAL, "oswaldo.log")
    limite_log = getattr(sys.stdout, "max_linhas", 50)    # mesmo número que o logger.py usa
    try:
        linhas = max(10, min(300, int(linhas)))
    except (TypeError, ValueError):
        linhas = 120

    def _ler():
        with open(caminho, "r", encoding="utf-8", errors="replace") as f:
            return f.read().splitlines()

    try:
        todas = _ler()
        if not todas:                  # o logger regrava o arquivo a cada print; tenta de novo
            time.sleep(0.3)
            todas = _ler()
    except FileNotFoundError:
        return "⚠️ Ainda não existe arquivo de log."
    except Exception as e:
        return f"⚠️ Não consegui ler o log: `{e}`"

    filtro = str(filtro or "").strip().lower()
    if filtro:
        todas = [l for l in todas if filtro in l.lower()]
        if not todas:
            return (f"Nenhuma linha do log contém `{filtro}` (o log guarda só as últimas "
                    f"{limite_log} linhas, então algo mais antigo pode já ter sido apagado).")

    trecho = todas[-linhas:]
    texto = _SEGREDOS.sub("***", "\n".join(trecho))
    if len(texto) > 6000:
        texto = "(início cortado)\n" + texto[-6000:]

    return (
        f"Agora são {time.strftime('%H:%M:%S')}. "
        f"O log guarda APENAS as últimas {limite_log} linhas: a mais antiga fica no topo e a MAIS RECENTE "
        f"é a última linha. Eventos antigos já foram apagados. Cada linha começa com o horário (sem data).\n\n"
        f"Linhas lidas ({len(trecho)}):\n{texto}\n\n"
        "Resuma para o dono em poucas linhas: se houve erro ou aviso, qual foi, a que horas (compare com a hora "
        "de agora) e a causa provável. Se não houver erro, diga que não há erro nas últimas linhas do log, "
        "sem afirmar que nunca houve, porque erros mais antigos podem já ter saído do log."
    )

LIMITE_TEMP_CPU = 92          # °C: acima disso o Oswaldo oferece o modo economia
REARME_TEMP = 85              # °C: só volta a perguntar depois que esfriar abaixo disso...
REPERGUNTAR_APOS = 600        # ...ou se continuar quente por tanto tempo (segundos)
INTERVALO_TEMP = 5            # segundos entre leituras
TEMPO_RESPOSTA_TEMP = 45      # segundos esperando o s/n
VOLTAR_DESEMPENHO_APOS = 600  # segundos no economia antes de perguntar se volta ao desempenho


def _plano_energia_atual():
    try:
        r = subprocess.run(["powercfg", "/getactivescheme"], capture_output=True, creationflags=0x08000000)
        return (r.stdout or b"").decode("cp850", errors="replace").lower()
    except Exception:
        return ""

def _oferecer_desempenho():
    import threading
    import estado
    from discord_bot import enviar_pv

    plano = _plano_energia_atual()
    if not ("economia" in plano or "power saver" in plano):
        return                                   # você já mudou o plano por conta própria

    temp = _obter_temp_cpu_afterburner()
    txt_temp = f" A CPU está a {temp:.0f}°C agora." if temp is not None else ""
    evento = threading.Event()

    def _responder(aceitou):
        evento.set()
        if aceitou:
            return acao_modo_energia("desempenho")
        return "👍 Ok, continuo no modo economia."

    token = estado.registrar_autorizacao(_responder)
    try:
        enviar_pv(
            f"🔋 Faz {VOLTAR_DESEMPENHO_APOS // 60} min no modo economia.{txt_temp}\n"
            f"Quer voltar para o **modo desempenho**? Responda **s** ou **n** "
            f"(ou Ctrl+PgUp / Ctrl+PgDn). Sem resposta em {TEMPO_RESPOSTA_TEMP}s, continuo no economia."
        )
        try:
            from voz import tocar_bip
            tocar_bip(700, 0.15)
        except Exception:
            pass
        if not evento.wait(TEMPO_RESPOSTA_TEMP):
            enviar_pv("⌛ Sem resposta, continuo no modo economia.")
    finally:
        estado.remover_autorizacao(token)

def _oferecer_economia(temp):
    import threading
    import estado
    from discord_bot import enviar_pv

    evento = threading.Event()

    def _responder(aceitou):
        evento.set()
        if aceitou:
            resultado = acao_modo_energia("economia")
            if not resultado.startswith("⚠️"):                                            # NOVO
                temporizador = threading.Timer(VOLTAR_DESEMPENHO_APOS, _oferecer_desempenho)   # NOVO
                temporizador.daemon = True                                                # NOVO
                temporizador.start()                                                      # NOVO
                resultado += f"\nEm {VOLTAR_DESEMPENHO_APOS // 60} min te pergunto se quer voltar ao desempenho."   # NOVO
            return resultado
        return "👍 Ok, mantendo o modo de energia como está."

    token = estado.registrar_autorizacao(_responder)
    try:
        enviar_pv(
            f"🌡️ **CPU a {temp:.0f}°C** (limite {LIMITE_TEMP_CPU}°C).\n"
            f"Quer que eu coloque no **modo economia de energia**? Responda **s** ou **n** "
            f"(ou Ctrl+PgUp / Ctrl+PgDn). Sem resposta em {TEMPO_RESPOSTA_TEMP}s, mantenho como está."
        )
        try:
            from voz import tocar_bip
            tocar_bip(500, 0.15)
        except Exception:
            pass
        if not evento.wait(TEMPO_RESPOSTA_TEMP):
            enviar_pv("⌛ Sem resposta, mantive o modo de energia como estava.")
    finally:
        estado.remover_autorizacao(token)


def loop_vigia_temperatura():
    sem_sensor = False
    armado = True
    ultimo_aviso = 0.0
    while True:
        time.sleep(30 if sem_sensor else INTERVALO_TEMP)
        try:
            temp = _obter_temp_cpu_afterburner()
            if temp is None:
                if not sem_sensor:
                    print("[Temperatura] sensor indisponível (o MSI Afterburner está aberto?); tento de novo a cada 30s")
                sem_sensor = True
                continue
            if sem_sensor:
                print("[Temperatura] sensor encontrado; vigiando.")
                sem_sensor = False

            if temp < REARME_TEMP:
                armado = True
            if temp >= LIMITE_TEMP_CPU and (armado or time.time() - ultimo_aviso > REPERGUNTAR_APOS):
                armado = False
                ultimo_aviso = time.time()
                plano = _plano_energia_atual()
                if "economia" in plano or "power saver" in plano:
                    continue                       # já está no economia: não pergunta
                _oferecer_economia(temp)
        except Exception as e:
            print(f"[ERRO Temperatura] {e}")


# ===================== Mãos: mouse e teclado (usadas pelo agente de objetivos) =====================
_INPUT_MOUSE, _INPUT_KEYBOARD = 0, 1
_BOTOES_MOUSE = {"esquerdo": (0x0002, 0x0004), "direito": (0x0008, 0x0010)}   # (apertar, soltar)
_MOUSEEVENTF_WHEEL = 0x0800
_MOUSEEVENTF_MOVE = 0x0001          # movimento RELATIVO (sem o flag ABSOLUTE): é o que gira a câmera de um jogo com o mouse preso
_KEYEVENTF_SCANCODE = 0x0008
_MAPVK_VK_TO_VSC = 0
_KEYEVENTF_EXTENDEDKEY, _KEYEVENTF_KEYUP, _KEYEVENTF_UNICODE = 0x0001, 0x0002, 0x0004


class _MOUSEINPUT(ctypes.Structure):
    _fields_ = [("dx", wintypes.LONG), ("dy", wintypes.LONG), ("mouseData", wintypes.DWORD),
                ("dwFlags", wintypes.DWORD), ("time", wintypes.DWORD), ("dwExtraInfo", ctypes.c_size_t)]


class _KEYBDINPUT(ctypes.Structure):
    _fields_ = [("wVk", wintypes.WORD), ("wScan", wintypes.WORD), ("dwFlags", wintypes.DWORD),
                ("time", wintypes.DWORD), ("dwExtraInfo", ctypes.c_size_t)]


class _INPUTUNION(ctypes.Union):
    _fields_ = [("mi", _MOUSEINPUT), ("ki", _KEYBDINPUT)]


class _INPUT(ctypes.Structure):
    _fields_ = [("type", wintypes.DWORD), ("u", _INPUTUNION)]


_TECLAS = {
    "enter": 0x0D, "esc": 0x1B, "escape": 0x1B, "tab": 0x09, "space": 0x20, "backspace": 0x08,
    "delete": 0x2E, "del": 0x2E, "home": 0x24, "end": 0x23, "pageup": 0x21, "pagedown": 0x22,
    "left": 0x25, "up": 0x26, "right": 0x27, "down": 0x28,
    "ctrl": 0x11, "control": 0x11, "shift": 0x10, "alt": 0x12, "win": 0x5B, "windows": 0x5B,
}
_TECLAS_ESTENDIDAS = {0x21, 0x22, 0x23, 0x24, 0x25, 0x26, 0x27, 0x28, 0x2E, 0x5B}


def _enviar_input(*entradas):
    arr = (_INPUT * len(entradas))(*entradas)
    ctypes.windll.user32.SendInput(len(entradas), arr, ctypes.sizeof(_INPUT))


def _mouse_input(flags, dados=0, dx=0, dy=0):
    e = _INPUT()
    e.type = _INPUT_MOUSE
    e.u.mi = _MOUSEINPUT(dx, dy, dados & 0xFFFFFFFF, flags, 0, 0)
    return e


def _tecla_input(vk=0, subir=False, unicode_=None, scancode=False):
    e = _INPUT()
    e.type = _INPUT_KEYBOARD
    if unicode_ is not None:
        flags = _KEYEVENTF_UNICODE | (_KEYEVENTF_KEYUP if subir else 0)
        e.u.ki = _KEYBDINPUT(0, unicode_, flags, 0, 0)
    elif scancode:
        # jogos com DirectInput/raw input ignoram tecla que chega só com o código virtual: manda o scancode da tecla
        scan = ctypes.windll.user32.MapVirtualKeyW(vk, _MAPVK_VK_TO_VSC)
        flags = (_KEYEVENTF_SCANCODE | (_KEYEVENTF_EXTENDEDKEY if vk in _TECLAS_ESTENDIDAS else 0)
                 | (_KEYEVENTF_KEYUP if subir else 0))
        e.u.ki = _KEYBDINPUT(0, scan, flags, 0, 0)
    else:
        flags = (_KEYEVENTF_EXTENDEDKEY if vk in _TECLAS_ESTENDIDAS else 0) | (_KEYEVENTF_KEYUP if subir else 0)
        e.u.ki = _KEYBDINPUT(vk, 0, flags, 0, 0)
    return e


def _vk_de(nome):
    n = str(nome).strip().lower()
    if n in _TECLAS:
        return _TECLAS[n]
    if len(n) == 1 and n.isalnum():
        return ord(n.upper())
    if re.fullmatch(r"f(?:[1-9]|1[0-2])", n):
        return 0x70 + int(n[1:]) - 1
    return None


def posicao_mouse():
    pt = wintypes.POINT()
    ctypes.windll.user32.GetCursorPos(ctypes.byref(pt))
    return pt.x, pt.y


def mouse_mover(x, y):
    try:
        ctypes.windll.user32.SetProcessDPIAware()   # coordenadas em pixels reais, iguais às da captura
    except Exception:
        pass
    ctypes.windll.user32.SetCursorPos(int(x), int(y))
    time.sleep(0.05)


def mouse_clicar(x, y, botao="esquerdo", duplo=False):
    apertar, soltar = _BOTOES_MOUSE.get(botao, _BOTOES_MOUSE["esquerdo"])
    mouse_mover(x, y)
    for _ in range(2 if duplo else 1):
        _enviar_input(_mouse_input(apertar))
        time.sleep(0.04)
        _enviar_input(_mouse_input(soltar))
        time.sleep(0.08)


def mouse_rolar(x, y, entalhes):
    """entalhes > 0 rola para cima, < 0 para baixo."""
    mouse_mover(x, y)
    _enviar_input(_mouse_input(_MOUSEEVENTF_WHEEL, int(entalhes * 120)))


def teclado_combinacao(combo):
    """'enter', 'ctrl+l', 'alt+tab'... Devolve False se alguma tecla não for reconhecida."""
    vks = [_vk_de(p) for p in re.split(r"\s*\+\s*", str(combo).strip()) if p]
    if not vks or any(v is None for v in vks):
        return False
    for vk in vks:
        _enviar_input(_tecla_input(vk))
        time.sleep(0.03)
    for vk in reversed(vks):
        _enviar_input(_tecla_input(vk, subir=True))
        time.sleep(0.03)
    return True


def teclado_digitar(texto):
    for ch in str(texto):
        if ch == "\n":
            teclado_combinacao("enter")
            continue
        dados = ch.encode("utf-16-le")
        for i in range(0, len(dados), 2):
            unidade = int.from_bytes(dados[i:i + 2], "little")
            _enviar_input(_tecla_input(unicode_=unidade), _tecla_input(subir=True, unicode_=unidade))
        time.sleep(0.02)


def _esperar_input(segundos, parar=None):
    """Espera `segundos`; um threading.Event `parar` (se vier) só encurta a espera."""
    if parar is not None:
        parar.wait(segundos)
    else:
        time.sleep(segundos)


def teclado_segurar(combo, segundos, parar=None, scancode=True):
    """Segura a(s) tecla(s) apertada(s) por `segundos` e depois solta ('w', 'shift+w', 'space').
    Devolve False, sem apertar nada, se alguma tecla não for reconhecida.
    scancode=True manda o scancode da tecla (jogos com DirectInput/raw input ignoram tecla só com código virtual).
    A tecla só é solta aqui, no fim da própria ação: não há "soltar tudo" em outro lugar, então se o processo
    morrer no meio do tempo a tecla fica apertada."""
    vks = [_vk_de(p) for p in re.split(r"\s*\+\s*", str(combo).strip()) if p]
    if not vks or any(v is None for v in vks):
        return False
    for vk in vks:
        _enviar_input(_tecla_input(vk, scancode=scancode))
        time.sleep(0.02)
    _esperar_input(segundos, parar)
    for vk in reversed(vks):
        _enviar_input(_tecla_input(vk, subir=True, scancode=scancode))
        time.sleep(0.02)
    return True


def mouse_segurar(botao, segundos, parar=None):
    """Segura o botão do mouse ('esquerdo' ou 'direito') apertado por `segundos`, SEM mexer o cursor, e solta.
    Devolve False, sem apertar nada, se o botão não for reconhecido. Mesma observação do teclado_segurar sobre soltar."""
    if botao not in _BOTOES_MOUSE:
        return False
    apertar, soltar = _BOTOES_MOUSE[botao]
    _enviar_input(_mouse_input(apertar))
    _esperar_input(segundos, parar)
    _enviar_input(_mouse_input(soltar))
    return True


def mouse_olhar(dx, dy):
    """Move o mouse RELATIVAMENTE (câmera de jogo com o mouse preso): dx > 0 vai para a direita, dy > 0 para baixo,
    em pixels do mouse. Vai em pedaços de uns 25 px, para o jogo não descartar um salto grande."""
    dx, dy = int(dx), int(dy)
    if not (dx or dy):
        return
    n = max(1, min(60, max(abs(dx), abs(dy)) // 25))
    for i in range(1, n + 1):
        px = round(dx * i / n) - round(dx * (i - 1) / n)
        py = round(dy * i / n) - round(dy * (i - 1) / n)
        _enviar_input(_mouse_input(_MOUSEEVENTF_MOVE, 0, px, py))
        time.sleep(0.008)


# ===================== Janelas: listar, focar, mover entre monitores =====================
_SW_MINIMIZE, _SW_MAXIMIZE, _SW_RESTORE = 6, 3, 9
_SWP_NOZORDER, _SWP_NOACTIVATE = 0x0004, 0x0010
_CLASSES_IGNORADAS = {"Shell_TrayWnd", "Shell_SecondaryTrayWnd", "Progman", "WorkerW", "Windows.UI.Core.CoreWindow"}


def _sem_acento(texto):
    import unicodedata
    s = unicodedata.normalize("NFD", str(texto).lower())
    return "".join(c for c in s if not unicodedata.combining(c))


def _nome_exe(pid):
    k32 = ctypes.WinDLL("kernel32")
    k32.OpenProcess.restype = wintypes.HANDLE
    k32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    k32.CloseHandle.argtypes = [wintypes.HANDLE]
    h = k32.OpenProcess(0x1000, False, pid)          # PROCESS_QUERY_LIMITED_INFORMATION
    if not h:
        return ""
    try:
        buf = ctypes.create_unicode_buffer(520)
        tam = wintypes.DWORD(520)
        if k32.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(tam)):
            return os.path.basename(buf.value).lower()
        return ""
    finally:
        k32.CloseHandle(h)


def _tela_do_ponto(telas, x, y):
    """Número da tela (mesma numeração das capturas) que contém o ponto, ou None."""
    for i, t in enumerate(telas, start=1):
        if t["left"] <= x < t["left"] + t["width"] and t["top"] <= y < t["top"] + t["height"]:
            return i
    return None


def listar_janelas():
    """Janelas de topo visíveis e com título, da mais à frente para a mais ao fundo.
    Cada item: {"hwnd", "titulo", "exe", "tela" (None se minimizada), "estado" (normal|minimizada|maximizada), "foco"}."""
    from acoes.captura import geometria_telas
    user32 = ctypes.WinDLL("user32")
    dwm = ctypes.WinDLL("dwmapi")
    telas = geometria_telas()
    foco = user32.GetForegroundWindow()
    achadas = []

    def _cb(hwnd, _):
        try:
            if not user32.IsWindowVisible(hwnd):
                return True
            cloaked = wintypes.DWORD(0)
            dwm.DwmGetWindowAttribute(hwnd, 14, ctypes.byref(cloaked), ctypes.sizeof(cloaked))   # 14 = DWMWA_CLOAKED
            if cloaked.value:
                return True
            n = user32.GetWindowTextLengthW(hwnd)
            if n == 0:
                return True
            buf = ctypes.create_unicode_buffer(n + 1)
            user32.GetWindowTextW(hwnd, buf, n + 1)
            titulo = buf.value.strip()
            cls = ctypes.create_unicode_buffer(256)
            user32.GetClassNameW(hwnd, cls, 256)
            if not titulo or cls.value in _CLASSES_IGNORADAS:
                return True
            ex = user32.GetWindowLongW(hwnd, -20)                   # GWL_EXSTYLE
            if (ex & 0x80) and not (ex & 0x40000):                  # janela auxiliar (TOOLWINDOW sem APPWINDOW)
                return True
            minimizada = bool(user32.IsIconic(hwnd))
            rect = wintypes.RECT()
            user32.GetWindowRect(hwnd, ctypes.byref(rect))
            tela = None if minimizada else _tela_do_ponto(telas, (rect.left + rect.right) // 2, (rect.top + rect.bottom) // 2)
            pid = wintypes.DWORD(0)
            user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
            achadas.append({
                "hwnd": hwnd, "titulo": titulo, "exe": _nome_exe(pid.value), "tela": tela,
                "estado": "minimizada" if minimizada else ("maximizada" if user32.IsZoomed(hwnd) else "normal"),
                "foco": hwnd == foco,
            })
        except Exception:
            pass
        return True

    proc = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)(_cb)
    user32.EnumWindows(proc, 0)
    return achadas


def descrever_janelas(limite=12):
    linhas = []
    for j in listar_janelas()[:limite]:
        onde = f"tela {j['tela']}" if j["tela"] else "sem tela"
        extra = "" if j["estado"] == "normal" else f", {j['estado']}"
        marca = "  ← EM FOCO" if j["foco"] else ""
        linhas.append(f"- «{j['titulo'][:70]}» ({j['exe'] or '?'}, {onde}{extra}){marca}")
    return "\n".join(linhas) or "(nenhuma janela encontrada)"


def titulo_janela_foco():
    user32 = ctypes.WinDLL("user32")
    hwnd = user32.GetForegroundWindow()
    buf = ctypes.create_unicode_buffer(256)
    user32.GetWindowTextW(hwnd, buf, 256)
    return buf.value


def achar_janelas(consulta):
    """Janelas cujo título ou nome do programa contém TODAS as palavras da consulta (sem acento, sem maiúsculas).
    As minimizadas ficam por último; entre as demais vale a ordem de frente para o fundo."""
    palavras = _sem_acento(consulta).split()
    if not palavras:
        return []
    achadas = [j for j in listar_janelas() if all(p in _sem_acento(f"{j['titulo']} {j['exe']}") for p in palavras)]
    achadas.sort(key=lambda j: j["estado"] == "minimizada")
    return achadas


def focar_janela(hwnd):
    """Traz a janela para a frente (restaura se estiver minimizada). Devolve True se ela ficou em foco."""
    user32 = ctypes.WinDLL("user32")
    k32 = ctypes.WinDLL("kernel32")
    if not user32.IsWindow(hwnd):
        return False
    if user32.IsIconic(hwnd):
        user32.ShowWindow(hwnd, _SW_RESTORE)
    # o Windows só deixa trazer para a frente quem "tem a entrada": liga a nossa fila de entrada à da janela em foco
    atual = user32.GetForegroundWindow()
    tid_atual = user32.GetWindowThreadProcessId(atual, None) if atual else 0
    tid_eu = k32.GetCurrentThreadId()
    ligou = bool(tid_atual and tid_atual != tid_eu and user32.AttachThreadInput(tid_eu, tid_atual, True))
    try:
        user32.BringWindowToTop(hwnd)
        user32.SetForegroundWindow(hwnd)
    finally:
        if ligou:
            user32.AttachThreadInput(tid_eu, tid_atual, False)
    time.sleep(0.15)
    if user32.GetForegroundWindow() != hwnd:
        user32.SwitchToThisWindow(hwnd, True)           # plano B (não documentado, mas costuma funcionar)
        time.sleep(0.15)
    return user32.GetForegroundWindow() == hwnd


def _posicao_na_tela(w, h, destino):
    """Tamanho (limitado a 90% da tela) e posição centralizada dentro da tela de destino."""
    w, h = min(w, int(destino["width"] * 0.9)), min(h, int(destino["height"] * 0.9))
    return destino["left"] + (destino["width"] - w) // 2, destino["top"] + (destino["height"] - h) // 2, w, h


def mover_janela_para_tela(hwnd, tela):
    from acoes.captura import geometria_telas
    telas = geometria_telas()
    tela = int(tela)
    if tela < 1 or tela > len(telas):
        raise ValueError(f"a tela {tela} não existe (há {len(telas)})")
    user32 = ctypes.WinDLL("user32")
    maximizada = bool(user32.IsZoomed(hwnd))
    if user32.IsIconic(hwnd) or maximizada:
        user32.ShowWindow(hwnd, _SW_RESTORE)            # só dá para mover a janela "solta"
    rect = wintypes.RECT()
    user32.GetWindowRect(hwnd, ctypes.byref(rect))
    x, y, w, h = _posicao_na_tela(rect.right - rect.left, rect.bottom - rect.top, telas[tela - 1])
    user32.SetWindowPos(hwnd, 0, x, y, w, h, _SWP_NOZORDER | _SWP_NOACTIVATE)
    if maximizada:
        user32.ShowWindow(hwnd, _SW_MAXIMIZE)


def acao_janela(consulta, acao, tela=None):
    """Controla uma janela pelo nome (trecho do título ou do programa).
    acao: focar | mover (exige tela) | maximizar | minimizar | restaurar.
    Devolve (ok, texto, tela_onde_a_janela_ficou_ou_None)."""
    achadas = achar_janelas(consulta)
    if not achadas:
        return False, f"nenhuma janela encontrada para «{consulta}»", None
    j = achadas[0]
    hwnd = j["hwnd"]
    user32 = ctypes.WinDLL("user32")
    if acao == "mover":
        if tela in (None, ""):
            raise ValueError("faltou o número da tela de destino")
        mover_janela_para_tela(hwnd, tela)
        ok = focar_janela(hwnd)
    elif acao == "maximizar":
        user32.ShowWindow(hwnd, _SW_MAXIMIZE)
        ok = focar_janela(hwnd)
    elif acao == "minimizar":
        user32.ShowWindow(hwnd, _SW_MINIMIZE)
        ok = True
    elif acao == "restaurar":
        user32.ShowWindow(hwnd, _SW_RESTORE)
        ok = focar_janela(hwnd)
    else:
        ok = focar_janela(hwnd)

    time.sleep(0.3)
    agora = next((x for x in listar_janelas() if x["hwnd"] == hwnd), None)
    tela_final = agora["tela"] if agora else None
    onde = f"tela {tela_final}" if tela_final else "sem tela"
    if acao == "minimizar":
        return True, f"«{j['titulo'][:50]}» minimizada", None
    texto = f"{acao} «{j['titulo'][:50]}» → {onde}, " + ("em foco" if ok else "NÃO ficou em foco (pode ser uma janela de administrador)")
    return ok, texto, tela_final
