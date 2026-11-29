import logger  # Ativa o oswaldo.log antes de qualquer outro módulo
import os
import threading
import ctypes
from ctypes import wintypes

from lembretes import loop_verificador_json
from discord_bot import iniciar_bot_discord
from voz import tocar_bip, ouvir_e_processar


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

    print(f"Atalhos -> [Ctrl+Alt+L]: {'OK' if ok_combo else 'EM USO'} | [F8]: {'OK' if ok_f8 else 'EM USO'}")
    print("Oswaldo ativo em segundo plano!")

    threading.Thread(target=loop_verificador_json, daemon=True).start()
    threading.Thread(target=iniciar_bot_discord, daemon=True).start()

    msg = wintypes.MSG()
    WM_HOTKEY = 0x0312
    while user32.GetMessageA(ctypes.byref(msg), None, 0, 0) != 0:
        if msg.message == WM_HOTKEY:
            threading.Thread(target=ouvir_e_processar, daemon=True).start()
        user32.TranslateMessage(ctypes.byref(msg))
        user32.DispatchMessageA(ctypes.byref(msg))


if __name__ == "__main__":
    iniciar()