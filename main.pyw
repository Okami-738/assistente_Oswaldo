import logger  # Ativa o oswaldo.log antes de qualquer outro módulo
import os
import threading
import ctypes
from ctypes import wintypes
import time

from lembretes import loop_verificador_json
from discord_bot import iniciar_bot_discord
from voz import tocar_bip, ouvir_e_processar



def atalho_luz():
    from acoes.casa import acao_controlar_luz
    resultado = acao_controlar_luz("alternar", "quarto")
    print(f"[Atalho Luz] {resultado}")
    if resultado.startswith("⚠️"):
        tocar_bip(300, 0.2)   # erro
    elif "desligada" in resultado:
        tocar_bip(600, 0.1)   # apagou
    else:
        tocar_bip(900, 0.1)   # acendeu

def monitorar_atalho_luz():
    user32 = ctypes.windll.user32
    VK_ADD, VK_NUM7 = 0x6B, 0x67   # Numpad + e Numpad 7
    ja_acionado = False
    while True:
        ambos = (user32.GetAsyncKeyState(VK_ADD) & 0x8000) and (user32.GetAsyncKeyState(VK_NUM7) & 0x8000)
        if ambos and not ja_acionado:
            threading.Thread(target=atalho_luz, daemon=True).start()
        ja_acionado = bool(ambos)
        time.sleep(0.03)

def iniciar():
    mutex = ctypes.windll.kernel32.CreateMutexW(None, False, "OswaldoAssistenteUnicoMutex")
    if ctypes.windll.kernel32.GetLastError() == 183:  # ERROR_ALREADY_EXISTS
        print("[AVISO] Oswaldo já está em execução. Encerrando instância duplicada.")
        os._exit(0)

    tocar_bip(600, 0.1)
    tocar_bip(900, 0.1)

    user32 = ctypes.windll.user32
    ok_combo = user32.RegisterHotKey(None, 1, 0x0001 | 0x0002 | 0x4000, 0x4C)  # Ctrl+Alt+L
    ok_f8 = user32.RegisterHotKey(None, 2, 0x4000, 0x77)                       # F8



    print("Oswaldo ativo em segundo plano!")

    threading.Thread(target=loop_verificador_json, daemon=True).start()
    threading.Thread(target=iniciar_bot_discord, daemon=True).start()
    threading.Thread(target=monitorar_atalho_luz, daemon=True).start()
    
    msg = wintypes.MSG()
    WM_HOTKEY = 0x0312
    while user32.GetMessageA(ctypes.byref(msg), None, 0, 0) != 0:
        if msg.message == WM_HOTKEY:
            if msg.wParam in (3, 4):
                threading.Thread(target=atalho_luz, daemon=True).start()
            else:
                threading.Thread(target=ouvir_e_processar, daemon=True).start()
        user32.TranslateMessage(ctypes.byref(msg))
        user32.DispatchMessageA(ctypes.byref(msg))


if __name__ == "__main__":
    iniciar()