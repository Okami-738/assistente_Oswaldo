import logger  # Ativa o oswaldo.log antes de qualquer outro módulo
import os
import threading
import ctypes
from ctypes import wintypes

from lembretes import loop_verificador_json
from discord_bot import iniciar_bot_discord
from voz import tocar_bip, ouvir_e_processar, tts_alternar, tts_falar, tts_parar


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


def atalho_autorizacao(aceitou):
    import estado
    from discord_bot import enviar_pv
    houve, texto = estado.responder_autorizacao(aceitou)
    if not houve:
        tocar_bip(300, 0.15)       # nada pendente
        return
    tocar_bip(900 if aceitou else 500, 0.1)
    if texto:
        enviar_pv(texto)


def atalho_voz_saida():
    """Ctrl+F8: liga/desliga a leitura em voz alta das mensagens do Oswaldo."""
    from discord_bot import enviar_pv
    ligou = tts_alternar()
    print(f"[Atalho Voz] leitura em voz alta {'ligada' if ligou else 'desligada'}")
    if ligou:
        tocar_bip(900, 0.1)
        tts_falar("Leitura em voz alta ligada.", forcar=True)
        enviar_pv("🔊 Leitura em voz alta **ligada**. Para desligar: Ctrl+F8 ou `!falar`.")
    else:
        tocar_bip(500, 0.1)
        enviar_pv("🔇 Leitura em voz alta **desligada**.")


def parar_leitura():
    """Corta a fala em andamento (para o microfone não ouvir o próprio Oswaldo quando você chama por voz)."""
    try:
        tts_parar()
    except Exception as e:
        print(f"[ERRO Voz] {e}")


def iniciar():
    mutex = ctypes.windll.kernel32.CreateMutexW(None, False, "OswaldoAssistenteUnicoMutex")
    if ctypes.windll.kernel32.GetLastError() == 183:  # ERROR_ALREADY_EXISTS
        print("[AVISO] Oswaldo já está em execução. Encerrando instância duplicada.")
        os._exit(0)

    tocar_bip(600, 0.1)
    tocar_bip(900, 0.1)

    user32 = ctypes.windll.user32
    MOD_ALT = 0x0001
    MOD_CONTROL = 0x0002
    MOD_NOREPEAT = 0x4000
    MOD_CTRL = MOD_CONTROL | MOD_NOREPEAT

    atalhos = [
        (1, MOD_ALT | MOD_CONTROL | MOD_NOREPEAT, 0x4C, "Ctrl+Alt+L"),  # Voz
        (2, MOD_NOREPEAT, 0x77, "F8"),                                  # Voz
        (3, MOD_CTRL, 0x67, "Ctrl+Numpad 7"),                           # Luz quarto
        (4, MOD_CTRL, 0x21, "Ctrl+Page Up"),                            # Autorizar (Sim)
        (5, MOD_CTRL, 0x22, "Ctrl+Page Down"),                          # Recusar (Não)
        (6, MOD_CTRL, 0x77, "Ctrl+F8"),                                 # Leitura em voz alta (liga/desliga)
    ]

    for hotkey_id, mods, vk, nome in atalhos:
        if not user32.RegisterHotKey(None, hotkey_id, mods, vk):
            print(f"[AVISO] Falha ao registrar atalho {nome} (já em uso por outro programa).")

    print("Oswaldo ativo em segundo plano!")

    threading.Thread(target=loop_verificador_json, daemon=True).start()
    threading.Thread(target=iniciar_bot_discord, daemon=True).start()

    from acoes.sistema import loop_vigia_temperatura
    threading.Thread(target=loop_vigia_temperatura, daemon=True).start()

    from acoes.agenda_objetivos import loop_agendador_objetivos
    threading.Thread(target=loop_agendador_objetivos, daemon=True).start()   # objetivos agendados

    from acoes.ia_utils import loop_oferta_noticias
    threading.Thread(target=loop_oferta_noticias, daemon=True).start()       # oferta das notícias na 1ª vez do dia

    msg = wintypes.MSG()
    WM_HOTKEY = 0x0312
    while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) != 0:
        if msg.message == WM_HOTKEY:
            if msg.wParam in (1, 2):
                parar_leitura()
                threading.Thread(target=ouvir_e_processar, daemon=True).start()
            elif msg.wParam == 3:
                threading.Thread(target=atalho_luz, daemon=True).start()
            elif msg.wParam == 4:
                threading.Thread(target=atalho_autorizacao, args=(True,), daemon=True).start()
            elif msg.wParam == 5:
                threading.Thread(target=atalho_autorizacao, args=(False,), daemon=True).start()
            elif msg.wParam == 6:
                threading.Thread(target=atalho_voz_saida, daemon=True).start()
        user32.TranslateMessage(ctypes.byref(msg))
        user32.DispatchMessageW(ctypes.byref(msg))


if __name__ == "__main__":
    iniciar()