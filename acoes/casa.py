import os
import json
import tinytuya

from config import PASTA_CONFIG

ARQUIVO_DISPOSITIVOS = os.path.join(PASTA_CONFIG, "dispositivos.json")


def carregar_dispositivos():
    if not os.path.exists(ARQUIVO_DISPOSITIVOS):
        return {}
    try:
        with open(ARQUIVO_DISPOSITIVOS, "r", encoding="utf-8") as f:
            dados = json.load(f)
        return {k.strip().lower(): v for k, v in dados.items()}
    except Exception as e:
        print(f"[ERRO Dispositivos JSON]: {e}")
        return {}


def acao_controlar_luz(acao, nome_luz="quarto"):
    dispositivos = carregar_dispositivos()
    if not dispositivos:
        return "⚠️ Arquivo `config/dispositivos.json` não encontrado ou vazio."

    alvo = (nome_luz or "quarto").strip().lower()
    info = dispositivos.get(alvo)

    # Se só existe 1 luz cadastrada e o nome não bateu exato, usa ela como padrão
    if not info and len(dispositivos) == 1:
        alvo, info = next(iter(dispositivos.items()))
    elif not info:
        for chave, val in dispositivos.items():
            if chave in alvo or alvo in chave:
                alvo, info = chave, val
                break

    if not info:
        disponiveis = ", ".join(f"`{k}`" for k in dispositivos.keys())
        return f"⚠️ Luz **`{alvo}`** não encontrada. Cadastradas: {disponiveis}"

    try:
        dev = tinytuya.OutletDevice(
            dev_id=info["id"],
            address=info["ip"],
            local_key=info["local_key"],
            version=float(info.get("versao", 3.5)),
        )
        dev.set_socketTimeout(3)

        tecla = int(info.get("tecla", 1))
        acao_norm = acao.strip().lower()

        if acao_norm in ("ligar", "acender", "on"):
            dev.turn_on(switch=tecla)
            return f"💡 **Luz ({alvo}) ligada!**"

        if acao_norm in ("desligar", "apagar", "off"):
            dev.turn_off(switch=tecla)
            return f"🌑 **Luz ({alvo}) desligada!**"

        if acao_norm in ("alternar", "toggle"):
            status = dev.status()
            ligada = bool(status.get("dps", {}).get(str(tecla), False))
            if ligada:
                dev.turn_off(switch=tecla)
                return f"🌑 **Luz ({alvo}) desligada!**"
            dev.turn_on(switch=tecla)
            return f"💡 **Luz ({alvo}) ligada!**"

        return f"⚠️ Ação inválida para luz: `{acao}`"
    except Exception as e:
        return f"⚠️ Erro ao controlar a luz **`{alvo}`**: `{e}`"